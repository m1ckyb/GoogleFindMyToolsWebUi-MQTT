"""Home Assistant ingress support.

When this app runs as a Home Assistant add-on with `ingress: true`, the
browser sees it under a path like `/api/hassio_ingress/<random-token>/`.
Home Assistant's Supervisor strips that prefix before forwarding the request
to us, so routing works unchanged - but the *browser* still resolves every
root-relative URL (`href="/static/..."`, `fetch("/auth/...")`, ...) against
Home Assistant's origin, not against the ingress path. Every such URL would
404 outside the add-on.

Home Assistant passes the prefix in `X-Forwarded-Prefix` (2026.12+) and,
for older releases, `X-Ingress-Path`. This module:

* exposes the prefix to templates (`ingress_prefix`, used by base.html to
  publish `window.GFMT_INGRESS_PREFIX` for the handful of JS fetch/WebSocket
  URLs),
* rewrites root-relative URL attributes in HTML responses and `Location`
  headers on redirects, covering every server-rendered link/form/htmx target
  in one place instead of hand-prefixing each template,
* sets `scope["root_path"]` so framework-generated URLs are correct too.

Nothing here does anything when the headers are absent (standalone Docker,
local dev, or a proxy that doesn't set them).
"""

import re

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# X-Forwarded-Prefix is the standard header Home Assistant 2026.12+ sets;
# X-Ingress-Path is the HA-specific predecessor, kept as a fallback until
# Home Assistant removes it in 2027.12.
_PREFIX_HEADERS = ("x-forwarded-prefix", "x-ingress-path")

# Root-relative URL attributes the app actually emits. `(?!/)` leaves
# protocol-relative URLs (`//cdn.example/...`) alone, and `<use href="#...">`
# never matches because it doesn't start with a slash.
_URL_ATTR_RE = re.compile(
    rb'(?P<prefix>\b(?:href|src|action|formaction|hx-get|hx-post|hx-put|hx-patch|hx-delete)'
    rb'\s*=\s*["\'])(?P<path>/(?!/)[^"\']*)',
    re.IGNORECASE,
)

# Enough to hold an app page (the firmware page is the largest, well under
# this) while refusing to buffer something pathological.
_MAX_BUFFERED_HTML = 8 * 1024 * 1024


def normalize_prefix(value: str | None) -> str:
    """Return a safe, normalized prefix (`/api/hassio_ingress/token`) or "".

    Missing/blank input, "/", a value not starting with a slash, or one
    containing characters that could break out of an HTML attribute/header
    all normalize to "" (feature off) rather than being passed through.
    """
    value = (value or "").strip()
    if not value:
        return ""
    if not value.startswith("/"):
        value = "/" + value
    value = value.rstrip("/")
    if value in ("", "/"):
        return ""
    if any(ord(ch) < 32 or ch in "\"'<>\\" for ch in value):
        return ""
    return value


def request_prefix(request: Request) -> str:
    """The ingress path for this request, or "" outside Home Assistant."""
    for header in _PREFIX_HEADERS:
        prefix = normalize_prefix(request.headers.get(header))
        if prefix:
            return prefix
    return ""


def _rewrite_html(body: bytes, prefix: str) -> bytes:
    """Prefix root-relative URL attributes, byte-for-byte.

    Working on bytes rather than decoding to str means the response's own
    charset is preserved exactly (and a binary body mislabelled text/html
    can't raise halfway through).
    """
    prefix_bytes = prefix.encode("utf-8")

    def _replace(match: re.Match) -> bytes:
        path = match.group("path")
        if path == prefix_bytes or path.startswith(prefix_bytes + b"/"):
            return match.group(0)  # already prefixed (e.g. proxied HTML)
        return match.group("prefix") + prefix_bytes + path

    return _URL_ATTR_RE.sub(_replace, body)


class IngressPrefixMiddleware:
    """Prefix root-relative URLs in HTML/redirect responses.

    Pure ASGI rather than BaseHTTPMiddleware so the response body can be
    buffered only when it is actually text/html - JSON, files, and the VNC/
    WebSocket relays stream through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        prefix = ""
        for header, value in scope.get("headers") or []:
            name = header.decode("latin-1").lower()
            if name in _PREFIX_HEADERS:
                prefix = normalize_prefix(value.decode("latin-1"))
                if prefix:
                    break

        if not prefix:
            await self.app(scope, receive, send)
            return

        # Don't set root_path for static files - it breaks StaticFiles routing.
        # Static file URLs are already rewritten in HTML responses by this
        # middleware, so the browser sends the correct prefixed URLs. HA's
        # ingress strips the prefix before forwarding, so the app receives
        # the correct unprefixed path for file lookup.
        if not scope.get("path", "").startswith("/static/"):
            scope["root_path"] = prefix

        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return

        start_message: Message | None = None
        chunks: list[bytes] = []
        buffered_size = 0
        overflowed = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start_message, buffered_size, overflowed

            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                content_type = b""
                location = None
                for name, value in headers:
                    lname = name.lower()
                    if lname == b"content-type":
                        content_type = value
                    elif lname == b"location":
                        location = value

                if location and location.startswith(b"/") and not location.startswith(b"//"):
                    if not (location == prefix.encode() or location.startswith(prefix.encode() + b"/")):
                        headers = [
                            (name, prefix.encode() + value if name.lower() == b"location" else value)
                            for name, value in headers
                        ]

                if b"text/html" in content_type.lower():
                    # Content-length changes after the rewrite; let the server
                    # recompute it. Buffer the body so the rewrite can happen
                    # in one pass.
                    headers = [(name, value) for name, value in headers if name.lower() != b"content-length"]
                    start_message = {"type": "http.response.start", "status": message["status"], "headers": headers}
                    return

                await send({**message, "headers": headers})
                return

            if message["type"] == "http.response.body" and start_message is not None:
                chunk = message.get("body", b"")
                buffered_size += len(chunk)
                if buffered_size > _MAX_BUFFERED_HTML:
                    # Refuse to grow without bound: send what we have
                    # unmodified rather than risk memory exhaustion.
                    overflowed = True
                    await send(start_message)
                    for buffered in chunks:
                        await send({"type": "http.response.body", "body": buffered, "more_body": True})
                    await send({"type": "http.response.body", "body": chunk, "more_body": message.get("more_body", False)})
                    start_message = None
                    chunks.clear()
                    return
                chunks.append(chunk)
                if not message.get("more_body", False):
                    body = b"".join(chunks)
                    if not overflowed:
                        body = _rewrite_html(body, prefix)
                    await send(start_message)
                    await send({"type": "http.response.body", "body": body, "more_body": False})
                    start_message = None
                    chunks.clear()
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)

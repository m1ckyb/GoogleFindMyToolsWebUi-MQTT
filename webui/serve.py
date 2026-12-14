"""The Docker image's actual entrypoint (see docker/web/Dockerfile's CMD) -
replaces a bare `uvicorn webui.main:app` CLI invocation so startup can
decide whether to serve HTTPS, which port to bind, and which proxy
headers to trust.

Local dev via `uvicorn webui.main:app --reload` (see CONTRIBUTING.md) is
untouched by any of this - HTTPS only ever applies through this module.
When running as a Home Assistant add-on, HTTPS is disabled (HA handles TLS
through ingress via the Supervisor), the PORT env var is honoured, and the
Supervisor's network is trusted for forwarded headers.
"""

import os

import uvicorn

# webui.main (not just uvicorn.run's "webui.main:app" import-string below)
# is imported explicitly here so its logging.basicConfig() has already run
# before _uvicorn_kwargs() below gets a chance to log anything (it can, via
# tls.ensure_cert() logging the generated cert's fingerprint). Without this,
# that log call runs before any handler is configured on the root logger,
# and an INFO message with no handler configured is silently dropped
# entirely - not just unformatted, genuinely never shown - unlike a
# WARNING/ERROR, which at least reaches Python's own last-resort handler.
import webui.main  # noqa: F401
from webui import config, tls

# Docker network the Supervisor uses to reach add-ons. Trusting only this
# range for X-Forwarded-* means a request arriving from anywhere else can't
# spoof the client address/protocol.
_SUPERVISOR_CIDR = "172.30.32.0/23"


def _is_ha_addon() -> bool:
    """True when running inside a Home Assistant add-on.

    The Supervisor sets SUPERVISOR_TOKEN for add-ons; the standalone Docker
    image never has it. Used to auto-disable HTTPS (Home Assistant already
    terminates TLS for ingress) and to trust the Supervisor's proxy headers.
    """
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def _uvicorn_kwargs() -> dict:
    """Pure/no-I/O except the one deliberate exception: generating or
    loading the TLS cert when HTTPS_ENABLED, since that has to succeed
    before uvicorn can bind. Kept separate from the uvicorn.run() call
    below so this branch is unit-testable without starting a server."""
    # The Supervisor does not set PORT for ingress; it proxies to the port in
    # config.yaml's ingress_port, which the image already listens on. Honouring
    # PORT anyway makes the image usable behind a platform that does set it.
    port = int(os.environ.get("PORT", "4321"))

    kwargs = {"host": "0.0.0.0", "port": port, "proxy_headers": True}
    if _is_ha_addon():
        kwargs["forwarded_allow_ips"] = _SUPERVISOR_CIDR

    # HTTPS is disabled inside Home Assistant - its ingress terminates TLS
    # before forwarding to the add-on, so serving HTTPS here would break it.
    # The flag still works for the standalone image, e.g. to opt in behind
    # your own reverse proxy.
    if config.HTTPS_ENABLED and not _is_ha_addon():
        cert_path, key_path = tls.ensure_cert()
        kwargs["ssl_certfile"] = cert_path
        kwargs["ssl_keyfile"] = key_path

    return kwargs


if __name__ == "__main__":
    # Import-string form (not the imported `app` object) so this behaves
    # identically to the plain-HTTP CLI invocation it replaces.
    uvicorn.run("webui.main:app", **_uvicorn_kwargs())

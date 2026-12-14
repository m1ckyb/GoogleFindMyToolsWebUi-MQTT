"""Home Assistant ingress support (webui/ingress.py).

The middleware only ever activates when Home Assistant (or another proxy)
sets X-Forwarded-Prefix / X-Ingress-Path, so these tests drive it with a
small app of their own rather than the real one, plus one end-to-end check
against the real templates.
"""

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.testclient import TestClient

from webui.ingress import IngressPrefixMiddleware, normalize_prefix

_PREFIX = "/api/hassio_ingress/abc123"


@pytest.fixture
def app_client():
    app = FastAPI()
    app.add_middleware(IngressPrefixMiddleware)

    @app.get("/page")
    def page():
        return HTMLResponse(
            '<link rel="stylesheet" href="/static/app.css">'
            '<a href="/settings">Settings</a>'
            '<a href="https://example.com/x">external</a>'
            '<a href="//cdn.example.com/x">protocol-relative</a>'
            '<use href="#i-x"/>'
        )

    @app.get("/already-prefixed")
    def already_prefixed():
        return HTMLResponse(f'<a href="{_PREFIX}/settings">Settings</a>')

    @app.get("/go")
    def go():
        return RedirectResponse("/page")

    @app.get("/json")
    def json_route():
        return JSONResponse({"href": "/static/app.css"})

    with TestClient(app) as client:
        yield client


def test_no_prefix_leaves_html_untouched(app_client):
    resp = app_client.get("/page")
    assert 'href="/static/app.css"' in resp.text
    assert 'href="/settings"' in resp.text


def test_x_forwarded_prefix_rewrites_root_relative_urls(app_client):
    resp = app_client.get("/page", headers={"X-Forwarded-Prefix": _PREFIX})
    assert resp.status_code == 200
    assert f'href="{_PREFIX}/static/app.css"' in resp.text
    assert f'href="{_PREFIX}/settings"' in resp.text
    # Never rewrite anything that isn't root-relative.
    assert 'href="https://example.com/x"' in resp.text
    assert 'href="//cdn.example.com/x"' in resp.text
    assert 'href="#i-x"' in resp.text


def test_legacy_x_ingress_path_header_is_supported(app_client):
    resp = app_client.get("/page", headers={"X-Ingress-Path": _PREFIX})
    assert f'href="{_PREFIX}/static/app.css"' in resp.text


def test_redirect_location_is_prefixed(app_client):
    resp = app_client.get(
        "/go", headers={"X-Forwarded-Prefix": _PREFIX}, follow_redirects=False
    )
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == f"{_PREFIX}/page"


def test_json_is_not_rewritten(app_client):
    resp = app_client.get("/json", headers={"X-Forwarded-Prefix": _PREFIX})
    assert resp.json() == {"href": "/static/app.css"}


def test_already_prefixed_urls_are_not_doubled(app_client):
    resp = app_client.get(
        "/already-prefixed", headers={"X-Forwarded-Prefix": _PREFIX}
    )
    assert f'href="{_PREFIX}/settings"' in resp.text
    assert f'href="{_PREFIX}{_PREFIX}' not in resp.text


def test_invalid_prefix_is_ignored(app_client):
    resp = app_client.get("/page", headers={"X-Forwarded-Prefix": '"/><script>'})
    assert 'href="/static/app.css"' in resp.text


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, ""),
        ("", ""),
        ("/", ""),
        ("   ", ""),
        ("api/hassio_ingress/t", "/api/hassio_ingress/t"),
        ("/api/hassio_ingress/t/", "/api/hassio_ingress/t"),
        ('/api/"<script>', ""),
    ],
)
def test_normalize_prefix(raw, expected):
    assert normalize_prefix(raw) == expected


def test_real_app_rewrites_links_and_keeps_nav_highlight(client):
    resp = client.get("/", headers={"X-Forwarded-Prefix": _PREFIX})
    assert resp.status_code == 200
    assert f'href="{_PREFIX}/static/dist/app.css"' in resp.text
    # Nav highlighting still works even though the ingress prefix is not part
    # of the routed path (see webui/templating.py's _active_page).
    assert f'<a href="{_PREFIX}/" class="active">' in resp.text


def test_real_app_exposes_prefix_to_javascript(client):
    resp = client.get("/", headers={"X-Forwarded-Prefix": _PREFIX})
    assert f'window.GFMT_INGRESS_PREFIX = "{_PREFIX}"' in resp.text

from webui import config, serve, tls


def test_uvicorn_kwargs_are_plain_http_by_default(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(config, "HTTPS_ENABLED", False)

    def fail_if_called():
        raise AssertionError("ensure_cert() should never be called when HTTPS_ENABLED is False")

    monkeypatch.setattr(tls, "ensure_cert", fail_if_called)

    kwargs = serve._uvicorn_kwargs()
    assert kwargs == {"host": "0.0.0.0", "port": 4321, "proxy_headers": True}


def test_uvicorn_kwargs_honours_port(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setenv("PORT", "8080")
    monkeypatch.setattr(config, "HTTPS_ENABLED", False)

    assert serve._uvicorn_kwargs()["port"] == 8080


def test_uvicorn_kwargs_adds_ssl_files_when_https_enabled(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr(config, "HTTPS_ENABLED", True)

    calls = []

    def fake_ensure_cert():
        calls.append(1)
        return "/data/tls_cert.pem", "/data/tls_key.pem"

    monkeypatch.setattr(tls, "ensure_cert", fake_ensure_cert)

    kwargs = serve._uvicorn_kwargs()

    assert kwargs["host"] == "0.0.0.0"
    assert kwargs["port"] == 4321
    assert kwargs["ssl_certfile"] == "/data/tls_cert.pem"
    assert kwargs["ssl_keyfile"] == "/data/tls_key.pem"
    assert len(calls) == 1  # called exactly once, not per-kwarg


def test_uvicorn_kwargs_trusts_supervisor_and_skips_https_in_addon(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(config, "HTTPS_ENABLED", True)

    def fail_if_called():
        raise AssertionError("HA add-on ingress terminates TLS before forwarding")

    monkeypatch.setattr(tls, "ensure_cert", fail_if_called)

    kwargs = serve._uvicorn_kwargs()
    assert kwargs["forwarded_allow_ips"] == serve._SUPERVISOR_CIDR
    assert "ssl_certfile" not in kwargs


def test_ha_addon_detection(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert serve._is_ha_addon() is False
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    assert serve._is_ha_addon() is True

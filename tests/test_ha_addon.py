"""Home Assistant add-on option mapping (webui/ha_addon.py)."""

import json
import os

import pytest

from webui import ha_addon


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD", "MQTT_TOPIC_PREFIX"):
        monkeypatch.delenv(name, raising=False)


# ha_addon writes os.environ itself (exactly as it must in production), and
# monkeypatch cannot track a variable that was already absent, so those writes
# survive the fixture above. A leaked MQTT_HOST makes later tests try to
# connect to a real (nonexistent) broker - e.g. via the app-lifespan account
# publisher - and leaves an error in the Logs page's captured system log.
@pytest.fixture(autouse=True)
def no_mqtt_env_leak():
    try:
        yield
    finally:
        for name in ("MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD", "MQTT_TOPIC_PREFIX"):
            os.environ.pop(name, None)


def test_is_addon_follows_supervisor_token(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert ha_addon.is_addon() is False
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    assert ha_addon.is_addon() is True


def test_options_are_loaded_from_the_supervisor_path(monkeypatch, tmp_path):
    options_path = tmp_path / "options.json"
    options_path.write_text(
        json.dumps({"mqtt_enabled": True, "mqtt_topic_prefix": "home/trackers"})
    )
    monkeypatch.setattr(ha_addon, "_OPTIONS_PATH", str(options_path))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(ha_addon, "_apply_mqtt_service", lambda: None)

    applied = ha_addon.apply_addon_options()

    assert applied["mqtt_topic_prefix"] == "home/trackers"
    assert os.environ["MQTT_TOPIC_PREFIX"] == "home/trackers"


def test_topic_prefix_is_normalized(monkeypatch):
    monkeypatch.setattr(ha_addon, "_apply_mqtt_service", lambda: None)
    ha_addon.apply_addon_options({"mqtt_topic_prefix": " /my/trackers/ "})
    assert os.environ["MQTT_TOPIC_PREFIX"] == "my/trackers"


def test_blank_topic_prefix_keeps_the_default(monkeypatch):
    monkeypatch.setattr(ha_addon, "_apply_mqtt_service", lambda: None)
    ha_addon.apply_addon_options({"mqtt_topic_prefix": "  "})
    assert "MQTT_TOPIC_PREFIX" not in os.environ


def test_mqtt_enabled_looks_up_the_supervisor_broker(monkeypatch):
    calls = []
    monkeypatch.setattr(ha_addon, "_apply_mqtt_service", lambda: calls.append(1))
    ha_addon.apply_addon_options({"mqtt_enabled": True})
    assert calls == [1]


def test_mqtt_disabled_opts_out_even_with_injected_credentials(monkeypatch):
    monkeypatch.setenv("MQTT_HOST", "core-mosquitto")
    monkeypatch.setattr(
        ha_addon,
        "_apply_mqtt_service",
        lambda: pytest.fail("must not look up a broker when MQTT is disabled"),
    )

    ha_addon.apply_addon_options({"mqtt_enabled": False})

    assert os.environ["MQTT_HOST"] == ""


def test_apply_mqtt_service_fills_in_missing_credentials(monkeypatch):
    monkeypatch.setattr(
        ha_addon,
        "_supervisor_mqtt_config",
        lambda: {
            "host": "core-mosquitto",
            "port": 1883,
            "username": "addons",
            "password": "secret",
        },
    )

    ha_addon._apply_mqtt_service()

    assert os.environ["MQTT_HOST"] == "core-mosquitto"
    assert os.environ["MQTT_PORT"] == "1883"
    assert os.environ["MQTT_USERNAME"] == "addons"
    assert os.environ["MQTT_PASSWORD"] == "secret"


def test_apply_mqtt_service_keeps_existing_credentials(monkeypatch):
    monkeypatch.setenv("MQTT_HOST", "my-broker")
    monkeypatch.setattr(
        ha_addon,
        "_supervisor_mqtt_config",
        lambda: pytest.fail("should not ask the Supervisor when MQTT_HOST is already set"),
    )

    ha_addon._apply_mqtt_service()

    assert os.environ["MQTT_HOST"] == "my-broker"


def test_apply_mqtt_service_is_a_noop_without_a_broker(monkeypatch):
    monkeypatch.setattr(ha_addon, "_supervisor_mqtt_config", lambda: {})
    ha_addon._apply_mqtt_service()
    assert "MQTT_HOST" not in os.environ


def test_non_dict_options_are_ignored(monkeypatch):
    monkeypatch.setattr(ha_addon, "_apply_mqtt_service", lambda: pytest.fail("should not run"))
    assert ha_addon.apply_addon_options(["not", "a", "dict"]) == {}


def test_ensure_mqtt_configured_is_a_noop_outside_an_addon(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr(
        ha_addon, "_apply_mqtt_service", lambda: pytest.fail("should not run")
    )
    assert ha_addon.ensure_mqtt_configured() is False


def test_ensure_mqtt_configured_keeps_an_existing_broker(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setenv("MQTT_HOST", "my-broker")
    monkeypatch.setattr(
        ha_addon, "_apply_mqtt_service", lambda: pytest.fail("should not run")
    )
    assert ha_addon.ensure_mqtt_configured() is False


def test_ensure_mqtt_configured_respects_the_addon_opt_out(monkeypatch, tmp_path):
    options_path = tmp_path / "options.json"
    options_path.write_text(json.dumps({"mqtt_enabled": False}))
    monkeypatch.setattr(ha_addon, "_OPTIONS_PATH", str(options_path))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(
        ha_addon, "_apply_mqtt_service", lambda: pytest.fail("should not run")
    )
    assert ha_addon.ensure_mqtt_configured() is False


def test_ensure_mqtt_configured_picks_up_a_broker_that_appeared_late(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(
        ha_addon,
        "_supervisor_mqtt_config",
        lambda: {"host": "core-mosquitto", "port": 1883},
    )

    assert ha_addon.ensure_mqtt_configured() is True

    assert os.environ["MQTT_HOST"] == "core-mosquitto"
    assert os.environ["MQTT_PORT"] == "1883"


def test_ensure_mqtt_configured_reports_failure(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(ha_addon, "_supervisor_mqtt_config", lambda: {})

    assert ha_addon.ensure_mqtt_configured() is False
    assert not os.environ.get("MQTT_HOST")


def test_supervisor_mqtt_config_reads_the_wrapped_api_response(monkeypatch):
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "result": "ok",
                    "data": {"host": "core-mosquitto", "port": 1883, "ssl": False},
                }
            ).encode()

    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return _Response()

    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setattr(ha_addon.urllib.request, "urlopen", fake_urlopen)

    assert ha_addon._supervisor_mqtt_config() == {
        "host": "core-mosquitto",
        "port": 1883,
        "ssl": False,
    }
    assert captured["url"] == ha_addon._MQTT_SERVICE_URL
    assert captured["auth"] == "Bearer token"
    assert captured["timeout"] == ha_addon._SUPERVISOR_TIMEOUT_S


def test_supervisor_mqtt_config_is_empty_without_a_token(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr(
        ha_addon.urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("must not call the Supervisor without a token"),
    )
    assert ha_addon._supervisor_mqtt_config() == {}


def test_log_startup_status_is_silent_outside_an_addon(monkeypatch, caplog):
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setitem(ha_addon._status, "mqtt", ("warning", "distinctive-message"))
    ha_addon.log_startup_status()
    assert "distinctive-message" not in caplog.text


def test_log_startup_status_replays_the_mqtt_outcome(monkeypatch, caplog):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    monkeypatch.setitem(ha_addon._status, "mqtt", ("warning", "distinctive-message"))
    with caplog.at_level("WARNING", logger="webui.ha_addon"):
        ha_addon.log_startup_status()
    assert "distinctive-message" in caplog.text


def test_custom_mqtt_host_from_options(monkeypatch):
    """Add-on options for a custom MQTT broker override the Supervisor lookup."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    # Ensure no pre-existing MQTT env vars
    for name in ("MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    options = {
        "mqtt_enabled": True,
        "mqtt_host": "mqtt.example.com",
        "mqtt_port": 8883,
        "mqtt_username": "user",
        "mqtt_password": "pass",
        "mqtt_topic_prefix": "custom",
    }
    result = ha_addon.apply_addon_options(options)

    assert result == options
    assert os.environ["MQTT_HOST"] == "mqtt.example.com"
    assert os.environ["MQTT_PORT"] == "8883"
    assert os.environ["MQTT_USERNAME"] == "user"
    assert os.environ["MQTT_PASSWORD"] == "pass"
    assert os.environ["MQTT_TOPIC_PREFIX"] == "custom"
    assert ha_addon._status["mqtt"] == (
        "info",
        "Using MQTT broker from add-on options: mqtt.example.com:8883",
    )


def test_empty_mqtt_host_falls_back_to_supervisor(monkeypatch):
    """Blank mqtt_host defers to the Supervisor's MQTT integration."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    for name in ("MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setattr(ha_addon, "_supervisor_mqtt_config", lambda: {
        "host": "supervisor-broker",
        "port": 1883,
        "username": "ha",
        "password": "secret",
    })

    options = {"mqtt_enabled": True, "mqtt_host": ""}
    ha_addon.apply_addon_options(options)

    assert os.environ["MQTT_HOST"] == "supervisor-broker"
    assert ha_addon._status["mqtt"][1].startswith("Using Home Assistant's MQTT broker")

"""The periodic MQTT account-status loop (webui/mqtt_poller.py)."""

import asyncio

import pytest

import mqtt_publisher
from webui import ha_addon, mqtt_poller


def _one_iteration(monkeypatch) -> list[str]:
    """Run the loop body once by making its trailing sleep end the task."""
    calls: list[str] = []

    async def stop_after_one(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(mqtt_poller.asyncio, "sleep", stop_after_one)
    monkeypatch.setattr(
        mqtt_publisher, "publish_account_status", lambda: calls.append("publish")
    )
    return calls


async def test_account_loop_retries_the_supervisor_when_mqtt_is_unset(monkeypatch):
    monkeypatch.delenv("MQTT_HOST", raising=False)
    calls = _one_iteration(monkeypatch)

    def ensure():
        calls.append("ensure")
        return False

    monkeypatch.setattr(ha_addon, "ensure_mqtt_configured", ensure)

    with pytest.raises(asyncio.CancelledError):
        await mqtt_poller._account_status_loop()

    assert calls == ["ensure", "publish"]


async def test_account_loop_skips_the_retry_once_a_broker_is_known(monkeypatch):
    monkeypatch.setenv("MQTT_HOST", "core-mosquitto")
    calls = _one_iteration(monkeypatch)

    def ensure():
        pytest.fail("must not re-ask the Supervisor when MQTT_HOST is set")

    monkeypatch.setattr(ha_addon, "ensure_mqtt_configured", ensure)

    with pytest.raises(asyncio.CancelledError):
        await mqtt_poller._account_status_loop()

    assert calls == ["publish"]

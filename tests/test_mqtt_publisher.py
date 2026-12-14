"""Tests for MQTT publisher."""
import json
from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest

from mqtt_publisher import (
    _compute_location_status,
    _format_last_location,
    _get_config,
    _sanitize_device_id,
    _sanitize_topic,
    _to_isoformat,
    publish_account_status,
    publish_location,
)


@pytest.fixture
def mqtt_env(monkeypatch):
    """Set up MQTT environment variables."""
    monkeypatch.setenv("MQTT_HOST", "localhost")
    monkeypatch.setenv("MQTT_PORT", "1883")
    monkeypatch.setenv("MQTT_USERNAME", "testuser")
    monkeypatch.setenv("MQTT_PASSWORD", "testpass")
    monkeypatch.setenv("MQTT_TOPIC_PREFIX", "googlefindmy")


def test_get_config_with_env(mqtt_env):
    """Test reading config from environment variables."""
    config = _get_config()
    assert config is not None
    assert config["host"] == "localhost"
    assert config["port"] == 1883
    assert config["username"] == "testuser"
    assert config["password"] == "testpass"
    assert config["topic_prefix"] == "googlefindmy"


def test_get_config_disabled(monkeypatch):
    """Test that MQTT is disabled when MQTT_HOST is not set."""
    monkeypatch.delenv("MQTT_HOST", raising=False)
    config = _get_config()
    assert config is None


@patch("mqtt_publisher.mqtt.Client")
def test_ensure_client_retries_after_mqtt_is_configured_later(mock_client_class, monkeypatch):
    """A missing broker must not be cached as "permanently disabled"."""
    import mqtt_publisher

    monkeypatch.delenv("MQTT_HOST", raising=False)
    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    assert mqtt_publisher._ensure_client() is None
    assert mqtt_publisher._configured is False

    # The add-on bridge fills this in after the Supervisor knows the broker.
    monkeypatch.setenv("MQTT_HOST", "core-mosquitto")
    mock_client = Mock()
    mock_client_class.return_value = mock_client

    assert mqtt_publisher._ensure_client() is mock_client
    mock_client.connect.assert_called_once_with("core-mosquitto", 1883, keepalive=60)

    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False


def test_sanitize_topic():
    """Test topic sanitization."""
    assert _sanitize_topic("Michael's Wallet") == "Michael_s_Wallet"
    assert _sanitize_topic("My Phone (Work)") == "My_Phone__Work_"
    assert _sanitize_topic("test-device") == "test_device"
    assert _sanitize_topic("simple") == "simple"


def test_sanitize_device_id():
    """Test device_id sanitization for MQTT topics."""
    # UUID with hyphens
    assert _sanitize_device_id("abc-123-def") == "abc_123_def"
    # Already clean (Android ID)
    assert _sanitize_device_id("1234567890") == "1234567890"
    # Complex UUID
    assert _sanitize_device_id("6b0f41b7-0000-2ef9-ac1c-089e082ea830") == "6b0f41b7_0000_2ef9_ac1c_089e082ea830"


@patch("mqtt_publisher.mqtt.Client")
def test_publish_location(mock_client_class, mqtt_env):
    """Test publishing a location to MQTT."""
    mock_client = Mock()
    mock_client_class.return_value = mock_client
    mock_result = Mock()
    mock_result.rc = 0  # MQTT_ERR_SUCCESS
    mock_client.publish.return_value = mock_result

    # Reset the module-level state
    import mqtt_publisher
    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    success = publish_location(
        device_id="test-uuid",
        device_name="Test Device",
        latitude=37.7749,
        longitude=-122.4194,
        accuracy=10.0,
        battery_level=85,
        source="poll",
    )

    assert success is True
    mock_client.connect.assert_called_once()
    mock_client.loop_start.assert_called_once()

    # Verify publish was called multiple times:
    # 1x WebUI device discovery + 1x WebUI status + 12x device discovery
    # + 1x location = 15 total
    assert mock_client.publish.call_count == 15

    # Verify the last call is the location message
    calls = mock_client.publish.call_args_list
    location_call = calls[-1]
    topic = location_call[0][0]
    payload = json.loads(location_call[0][1])

    assert topic == "googlefindmy/test_uuid/location"
    assert payload["device_id"] == "test-uuid"
    assert payload["device_name"] == "Test Device"
    assert payload["latitude"] == 37.7749
    assert payload["longitude"] == -122.4194
    assert payload["accuracy"] == 10.0
    # Home Assistant reads GPS accuracy from this key - see the tracker fix.
    assert payload["gps_accuracy"] == 10.0
    assert payload["battery_level"] == 85
    assert payload["source"] == "poll"
    assert "last_seen" in payload
    assert "last_location" in payload
    assert "location_status" in payload
    assert payload["discarded_coarse_fix"] == "Not applicable"

    # Verify discovery config was published
    discovery_topics = [c[0][0] for c in calls[:-1]]
    assert "homeassistant/device/googlefindmy_webui/config" in discovery_topics

    # The parent device discovery must use HA's device-discovery schema:
    # device info under "device", entities under "components", plus "origin".
    webui_call = next(
        c for c in calls if c[0][0] == "homeassistant/device/googlefindmy_webui/config"
    )
    webui_config = json.loads(webui_call[0][1])
    assert webui_config["device"]["identifiers"] == ["googlefindmy_webui"]
    assert webui_config["origin"]["name"]
    assert webui_config["components"]["status"]["platform"] == "binary_sensor"
    account_component = webui_config["components"]["google_account"]
    assert account_component["platform"] == "sensor"
    assert account_component["state_topic"] == "googlefindmy/webui/google_account"
    assert account_component["json_attributes_topic"] == (
        "googlefindmy/webui/google_account/attributes"
    )
    # HA's sensor platform doesn't accept entity_category "config".
    assert "entity_category" not in account_component
    assert "identifiers" not in webui_config
    tracker_topic = "homeassistant/device_tracker/googlefindmy_test_uuid_tracker/config"
    assert tracker_topic in discovery_topics

    # The device_tracker must not set a state_topic/value_template: those make
    # HA use the raw JSON payload (or a literal not_home) as location_name and
    # bypass its zone calculation. json_attributes_topic is enough.
    tracker_call = next(c for c in calls if c[0][0] == tracker_topic)
    tracker_config = json.loads(tracker_call[0][1])
    assert "state_topic" not in tracker_config
    assert "value_template" not in tracker_config
    assert tracker_config["json_attributes_topic"] == "googlefindmy/test_uuid/location"
    assert tracker_config["source_type"] == "gps"
    assert "homeassistant/sensor/googlefindmy_test_uuid_last_location/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_last_seen/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_location_status/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_accuracy/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_battery/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_source/config" in discovery_topics
    assert "homeassistant/sensor/googlefindmy_test_uuid_discarded_coarse_fix/config" in discovery_topics
    assert "homeassistant/button/googlefindmy_test_uuid_locate_now/config" in discovery_topics
    assert "homeassistant/button/googlefindmy_test_uuid_play_sound/config" in discovery_topics
    assert "homeassistant/button/googlefindmy_test_uuid_stop_sound/config" in discovery_topics
    assert "homeassistant/number/googlefindmy_test_uuid_poll_interval/config" in discovery_topics

    mqtt_publisher.disconnect()


@patch("mqtt_publisher._account_status_values")
@patch("mqtt_publisher.mqtt.Client")
def test_publish_account_status(mock_client_class, mock_status_values, mqtt_env):
    """The Google account sensor publishes email state plus diagnostics."""
    mock_client = Mock()
    mock_client_class.return_value = mock_client
    mock_result = Mock()
    mock_result.rc = 0
    mock_client.publish.return_value = mock_result
    mock_status_values.return_value = {
        "state": "me@example.com",
        "attributes": {
            "signed_in": True,
            "api_queue_waiting": 0,
            "username_present": True,
        },
    }

    import mqtt_publisher
    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    assert publish_account_status() is True

    calls = mock_client.publish.call_args_list
    topics = [c[0][0] for c in calls]
    assert "googlefindmy/webui/google_account" in topics
    assert "googlefindmy/webui/google_account/attributes" in topics

    state_call = next(
        c for c in calls if c[0][0] == "googlefindmy/webui/google_account"
    )
    assert state_call[0][1] == "me@example.com"

    attrs_call = next(
        c for c in calls if c[0][0] == "googlefindmy/webui/google_account/attributes"
    )
    attrs = json.loads(attrs_call[0][1])
    assert attrs["signed_in"] is True
    assert attrs["api_queue_waiting"] == 0

    mqtt_publisher.disconnect()


@patch("mqtt_publisher.mqtt.Client")
def test_discovery_always_forced(mock_client_class, mqtt_env):
    """Test that discovery is always forced on every publish to handle device deletion."""
    mock_client = Mock()
    mock_client_class.return_value = mock_client
    mock_result = Mock()
    mock_result.rc = 0
    mock_client.publish.return_value = mock_result

    import mqtt_publisher
    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    # First publish - should include discovery
    publish_location(
        device_id="test-uuid",
        device_name="Test Device",
        latitude=37.7749,
        longitude=-122.4194,
    )
    first_call_count = mock_client.publish.call_count

    # Second publish - should ALSO include discovery (force=True)
    publish_location(
        device_id="test-uuid",
        device_name="Test Device",
        latitude=37.7749,
        longitude=-122.4194,
    )
    second_call_count = mock_client.publish.call_count

    # First publish: 1 WebUI discovery + 1 WebUI status + 12 device discovery
    # + 1 location = 15
    # Second publish: 12 device discovery + 1 location = 13 (WebUI already discovered)
    assert first_call_count == 15
    assert second_call_count == 28  # 15 + 13 (WebUI discovery only happens once)

    mqtt_publisher.disconnect()


@patch("mqtt_publisher._ensure_client")
def test_phone_discovery_is_ring_only(mock_ensure_client, mqtt_env):
    """A phone has no Spot locate path, so its discovery must only expose the
    sound buttons - never a device_tracker, sensors, Locate now, or a poll
    interval."""
    import mqtt_publisher

    mock_client = Mock()
    mock_result = Mock()
    mock_result.rc = 0
    mock_client.publish.return_value = mock_result
    mock_ensure_client.return_value = mock_client
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    assert mqtt_publisher.publish_discovery(
        "3827196246389519543", "Pixel 11 Pro XL", force=True, is_phone=True
    )

    topics = [call.args[0] for call in mock_client.publish.call_args_list]
    # Topics should use device_id (3827196246389519543), not device name
    assert topics == [
        "homeassistant/button/googlefindmy_3827196246389519543_play_sound/config",
        "homeassistant/button/googlefindmy_3827196246389519543_stop_sound/config",
    ]
    assert not any(
        part in topic for topic in topics
        for part in ("tracker", "sensor", "locate", "poll_interval")
    )

    subscribed = {call.args[0] for call in mock_client.subscribe.call_args_list}
    assert subscribed == {
        "googlefindmy/3827196246389519543/play_sound",
        "googlefindmy/3827196246389519543/stop_sound",
    }

    first_config = json.loads(mock_client.publish.call_args_list[0].args[1])
    assert first_config["device"]["model"] == "Android phone (ring only)"
    # Device name should still be in the config for display purposes
    assert first_config["device"]["name"] == "Pixel 11 Pro XL"
    # Registry should use device_id as the key
    assert mqtt_publisher._device_registry["3827196246389519543"]["is_phone"] is True
    assert mqtt_publisher._device_registry["3827196246389519543"]["device_name"] == "Pixel 11 Pro XL"


def test_to_isoformat_handles_none():
    """None should fall back to the current time (still a valid ISO string)."""
    result = _to_isoformat(None)
    assert isinstance(result, str)
    # Should parse back as an ISO datetime without raising
    datetime.fromisoformat(result)


def test_to_isoformat_handles_datetime():
    """Datetime objects should pass through with their timezone preserved."""
    dt = datetime(2026, 12, 5, 14, 25, 51, tzinfo=UTC)
    result = _to_isoformat(dt)
    assert result == dt.isoformat()


def test_to_isoformat_handles_int_timestamp():
    """Unix timestamps as integers must convert without raising (the bug fix)."""
    # This is exactly what the WebUI's location dict passes in
    ts = 1796478992
    result = _to_isoformat(ts)
    assert isinstance(result, str)
    parsed = datetime.fromisoformat(result)
    assert parsed.timestamp() == pytest.approx(float(ts), abs=1)


def test_to_isoformat_handles_float_timestamp():
    """Float timestamps should also work."""
    result = _to_isoformat(1796478992.5)
    datetime.fromisoformat(result)  # must parse


def test_to_isoformat_handles_string():
    """ISO strings should pass through unchanged."""
    iso = "2026-12-05T14:25:51+00:00"
    assert _to_isoformat(iso) == iso


def test_to_isoformat_handles_garbage():
    """Unexpected types must fall back to current time rather than crash."""
    result = _to_isoformat(object())
    datetime.fromisoformat(result)  # must parse


@patch("mqtt_publisher.mqtt.Client")
def test_publish_location_handles_int_timestamp(mock_client_class, mqtt_env):
    """publish_location must accept an integer 'time' (the real bug scenario)."""
    mock_client = Mock()
    mock_client_class.return_value = mock_client
    mock_result = Mock()
    mock_result.rc = 0
    mock_client.publish.return_value = mock_result

    import mqtt_publisher
    mqtt_publisher._mqtt_client = None
    mqtt_publisher._configured = False
    mqtt_publisher._discovered_devices.clear()
    mqtt_publisher._device_registry.clear()

    # This is exactly the shape the WebUI's location dict has in the logs
    success = publish_location(
        device_id="6b0f41b7-0000-2ef9-ac1c-089e082ea830",
        device_name="Michael's Wallet",
        latitude=-34.4293329,
        longitude=150.8881427,
        accuracy=32.16,
        last_seen=1796478992,  # Unix timestamp int - used to crash here
        source="manual",
    )

    assert success is True

    # Find the location publish call (last one)
    calls = mock_client.publish.call_args_list
    location_call = calls[-1]
    payload = json.loads(location_call[0][1])
    assert payload["latitude"] == -34.4293329
    assert payload["longitude"] == 150.8881427
    # last_seen should be an ISO string, not the original int
    assert isinstance(payload["last_seen"], str)
    datetime.fromisoformat(payload["last_seen"])

    mqtt_publisher.disconnect()


def test_format_last_location():
    """Test last location formatting."""
    # Normal case
    result = _format_last_location(37.7749, -122.4194)
    assert result == "37.774900, -122.419400"
    
    # Missing coordinates
    assert _format_last_location(None, -122.4194) == "Unknown"
    assert _format_last_location(37.7749, None) == "Unknown"
    assert _format_last_location(None, None) == "Unknown"


def test_compute_location_status():
    """Test location status computation."""
    from datetime import timedelta
    
    now = datetime.now(UTC)
    
    # Recent (within 30 minutes)
    recent = (now - timedelta(minutes=15)).isoformat()
    assert _compute_location_status(recent) == "OK"
    
    # Stale (30 min - 24 hours)
    stale = (now - timedelta(hours=12)).isoformat()
    assert _compute_location_status(stale) == "STALE"
    
    # Old (> 24 hours)
    old = (now - timedelta(days=2)).isoformat()
    assert _compute_location_status(old) == "OLD"
    
    # Invalid
    assert _compute_location_status("not-a-date") == "UNKNOWN"
    assert _compute_location_status(None) == "UNKNOWN"
    
    # Unix timestamp
    recent_ts = int((now - timedelta(minutes=10)).timestamp())
    assert _compute_location_status(recent_ts) == "OK"

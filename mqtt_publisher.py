"""MQTT publisher for Home Assistant integration.

Publishes tracker locations as JSON to MQTT topics, allowing Home Assistant
to receive updates via its MQTT integration (simpler than the custom
GoogleFindMy integration).

Configuration via environment variables:
    MQTT_HOST: MQTT broker hostname or IP (default: empty = disabled)
    MQTT_PORT: MQTT broker port (default: 1883)
    MQTT_USERNAME: MQTT username (optional)
    MQTT_PASSWORD: MQTT password (optional)
    MQTT_TOPIC_PREFIX: Topic prefix (default: googlefindmy)

Each tracker publishes to: {topic_prefix}/{device_name}/location
Payload format:
    {
        "device_id": "uuid",
        "device_name": "Michael's Wallet",
        "latitude": 37.7749,
        "longitude": -122.4194,
        "accuracy": 10,
        "last_seen": "2026-12-05T12:34:56Z",
        "battery_level": null,
        "source": "poll" | "locate",
        "is_own_report": true,
        "status": "LAST_KNOWN",
        "status_id": 1,
        "last_location": "37.7749, -122.4194"
    }

Command topics (for button entities):
    {topic_prefix}/{device_name}/locate_now - Trigger immediate location
    {topic_prefix}/{device_name}/play_sound - Start playing sound
    {topic_prefix}/{device_name}/stop_sound - Stop playing sound
"""

import json
import logging
import os
import threading
from datetime import UTC, datetime
from typing import Any

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)


def _to_isoformat(value: Any) -> str:
    """Convert a time value to an ISO 8601 string.

    Accepts datetime objects, numeric Unix timestamps (int/float), or ISO
    strings. Falls back to the current UTC time when the value can't be
    converted (keeps the payload shape consistent for Home Assistant's
    timestamp device class).
    """
    if value is None:
        return datetime.now(UTC).isoformat()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return datetime.now(UTC).isoformat()
    if isinstance(value, str):
        return value
    return datetime.now(UTC).isoformat()


def _format_last_location(latitude: float | None, longitude: float | None) -> str:
    """Format last location as a human-readable string."""
    if latitude is None or longitude is None:
        return "Unknown"
    return f"{latitude:.6f}, {longitude:.6f}"


def _compute_location_status(last_seen: Any) -> str:
    """Compute location status based on how recent the last_seen timestamp is.
    
    Returns:
        "OK" if within 30 minutes
        "STALE" if within 24 hours
        "OLD" if older than 24 hours
        "UNKNOWN" if timestamp is invalid
    """
    try:
        if isinstance(last_seen, str):
            # Parse ISO format
            dt = datetime.fromisoformat(last_seen.replace('Z', '+00:00'))
        elif isinstance(last_seen, (int, float)):
            dt = datetime.fromtimestamp(last_seen, tz=UTC)
        elif isinstance(last_seen, datetime):
            dt = last_seen
        else:
            return "UNKNOWN"
        
        # Ensure timezone-aware
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        
        now = datetime.now(UTC)
        age_minutes = (now - dt).total_seconds() / 60
        
        if age_minutes <= 30:
            return "OK"
        elif age_minutes <= 1440:  # 24 hours
            return "STALE"
        else:
            return "OLD"
    except Exception:
        return "UNKNOWN"




# Command topic handlers
async def _handle_locate_now(device_id: str, device_name: str) -> None:
    """Handle locate_now command from Home Assistant."""
    logger.info("MQTT command: locate_now for %s (%s)", device_name, device_id)
    try:
        from webui.deps import locate_device
        await locate_device(device_id, device_name)
        logger.info("MQTT command: locate_now completed for %s", device_name)
    except Exception as exc:
        logger.error("MQTT command: locate_now failed for %s: %s", device_name, exc)


def _handle_play_sound(device_id: str, device_name: str, is_phone: bool = False) -> None:
    """Handle play_sound command from Home Assistant."""
    logger.info("MQTT command: play_sound for %s (%s)", device_name, device_id)
    try:
        from NovaApi.ExecuteAction.PlaySound.sound_action import play_sound as nova_play_sound
        nova_play_sound(device_id, True, is_phone=is_phone)
        logger.info("MQTT command: play_sound started for %s", device_name)
    except Exception as exc:
        logger.error("MQTT command: play_sound failed for %s: %s", device_name, exc)


def _handle_stop_sound(device_id: str, device_name: str, is_phone: bool = False) -> None:
    """Handle stop_sound command from Home Assistant."""
    logger.info("MQTT command: stop_sound for %s (%s)", device_name, device_id)
    try:
        from NovaApi.ExecuteAction.PlaySound.sound_action import play_sound as nova_play_sound
        nova_play_sound(device_id, False, is_phone=is_phone)
        logger.info("MQTT command: stop_sound stopped for %s", device_name)
    except Exception as exc:
        logger.error("MQTT command: stop_sound failed for %s: %s", device_name, exc)


async def _handle_poll_interval(device_id: str, device_name: str, interval: int) -> None:
    """Handle poll_interval set command from Home Assistant."""
    logger.info("MQTT command: set poll_interval for %s (%s) to %d seconds", device_name, device_id, interval)
    try:
        from webui.forwarders import config_store
        
        # Get current device config
        device_cfg = config_store.get_device_config(device_id)
        
        # Create config if it doesn't exist
        if not device_cfg:
            logger.info("MQTT command: creating config for device %s", device_id)
            device_cfg = {
                "display_name": device_name,
                "endpoints": [],
                "mqtt": {}
            }
        
        # Update MQTT polling interval
        if "mqtt" not in device_cfg:
            device_cfg["mqtt"] = {}
        
        device_cfg["mqtt"]["polling_interval"] = interval
        # Enable polling if it's not already enabled
        device_cfg["mqtt"]["polling_enabled"] = True
        
        # Save updated config
        config_store.set_device_config(device_id, device_cfg)
        logger.info("MQTT command: poll_interval updated for %s to %d seconds", device_name, interval)
        
        # Publish the new state
        config = _get_config()
        topic = f"{config['topic_prefix']}/{_sanitize_device_id(device_id)}/poll_interval"
        client = _ensure_client()
        if client:
            client.publish(topic, str(interval), qos=1, retain=True)
            
        # Restart the poller with the new interval
        from webui.mqtt_poller import start_mqtt_polling, stop_mqtt_polling
        stop_mqtt_polling(device_id)
        start_mqtt_polling(device_id)
    except Exception as exc:
        logger.error("MQTT command: poll_interval failed for %s: %s", device_name, exc)


def _on_message(client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
    """Handle incoming MQTT messages from Home Assistant (button presses)."""
    import asyncio
    
    try:
        topic_parts = msg.topic.split('/')
        if len(topic_parts) < 3:
            logger.warning("MQTT command topic has unexpected format: %s", msg.topic)
            return
        
        # Extract device info from topic: prefix/device_name/command
        device_name_sanitized = topic_parts[-2]
        command = topic_parts[-1]
        
        # Handle poll_interval/set specially (topic ends with poll_interval/set)
        if len(topic_parts) >= 3 and topic_parts[-1] == "set" and topic_parts[-2] == "poll_interval":
            # This is a poll_interval/set command
            # Find the device name from the sanitized topic parts
            # Topic format: prefix/device_name/poll_interval/set
            if len(topic_parts) >= 4:
                device_name_sanitized = topic_parts[-3]
                device_info = _device_registry.get(device_name_sanitized)
                if not device_info:
                    logger.warning("MQTT command received for unknown device: %s", device_name_sanitized)
                    return
                
                device_id = device_info["device_id"]
                device_name = device_info["device_name"]

                if device_info.get("is_phone"):
                    logger.info(
                        "MQTT command: ignoring poll_interval for phone %s (phones are ring-only)",
                        device_name,
                    )
                    return

                try:
                    interval = int(msg.payload.decode())
                    # poll_interval is async, schedule it on the main event loop
                    if _main_loop is not None and _main_loop.is_running():
                        asyncio.run_coroutine_threadsafe(
                            _handle_poll_interval(device_id, device_name, interval),
                            _main_loop
                        )
                    else:
                        logger.error("Cannot schedule poll_interval: no main event loop available")
                except ValueError:
                    logger.error("MQTT command: invalid poll_interval value: %s", msg.payload)
            return
        
        # Look up the device in the registry for other commands
        device_info = _device_registry.get(device_name_sanitized)
        if not device_info:
            logger.warning("MQTT command received for unknown device: %s", device_name_sanitized)
            return
        
        device_id = device_info["device_id"]
        device_name = device_info["device_name"]
        
        if device_info.get("is_phone") and command == "locate_now":
            logger.info(
                "MQTT command: ignoring locate_now for phone %s (phones are ring-only)",
                device_name,
            )
            return

        # Handle the command
        if command == "locate_now":
            # locate_device is async, so we need to run it in the event loop
            try:
                # Schedule the coroutine on the main event loop
                if _main_loop is not None and _main_loop.is_running():
                    asyncio.run_coroutine_threadsafe(
                        _handle_locate_now(device_id, device_name), 
                        _main_loop
                    )
                else:
                    logger.error("Cannot schedule locate_now: no main event loop available")
            except Exception as loop_err:
                logger.error("Failed to schedule locate_now: %s", loop_err)
        elif command == "play_sound":
            _handle_play_sound(device_id, device_name, is_phone=bool(device_info.get("is_phone")))
        elif command == "stop_sound":
            _handle_stop_sound(device_id, device_name, is_phone=bool(device_info.get("is_phone")))
        else:
            logger.warning("MQTT unknown command: %s for device %s", command, device_name)
        
    except Exception as exc:
        logger.error("Error handling MQTT message: %s", exc)

# MQTT client singleton
_mqtt_client: mqtt.Client | None = None
_configured = False
# Reentrant: _ensure_client() calls publish_webui_discovery(), which calls
# _ensure_client() again on the same thread.
_init_lock = threading.RLock()
_discovered_devices: set[str] = set()  # Track which devices have been registered in HA
_device_registry: dict[str, dict[str, Any]] = {}  # sanitized_name -> {device_id, device_name, is_phone}
_main_loop = None  # Store reference to main event loop for cross-thread scheduling


def _get_config() -> dict[str, Any]:
    """Read MQTT configuration from environment variables."""
    host = os.getenv("MQTT_HOST", "").strip()
    if not host:
        return None

    return {
        "host": host,
        "port": int(os.getenv("MQTT_PORT", "1883")),
        "username": os.getenv("MQTT_USERNAME", ""),
        "password": os.getenv("MQTT_PASSWORD", ""),
        "topic_prefix": os.getenv("MQTT_TOPIC_PREFIX", "googlefindmy").strip("/"),
    }


def _sanitize_topic(device_name: str) -> str:
    """Convert device name to a valid MQTT topic segment.

    Replaces spaces and special characters with underscores.
    """
    return "".join(c if c.isalnum() else "_" for c in device_name)


def _sanitize_device_id(device_id: str) -> str:
    """Convert device_id to a valid MQTT topic segment.

    Device IDs can be:
    - UUIDs for trackers (e.g., "abc-123-def")
    - Android IDs for phones (e.g., "1234567890")

    Replaces hyphens with underscores to make them safe for MQTT topics.
    """
    return device_id.replace("-", "_")


def _ensure_client() -> mqtt.Client | None:
    """Initialize and connect the MQTT client if configured.

    Nothing is cached on failure: an unset MQTT_HOST or a refused connect
    leaves ``_configured`` False, so the next publish retries instead of
    silently staying offline forever. That matters most in a Home Assistant
    add-on, where this app and the Mosquitto broker can both be starting at
    boot and the broker's service registration may not be readable yet.
    """
    global _mqtt_client, _configured, _main_loop

    if _configured:
        return _mqtt_client

    with _init_lock:
        if _configured:
            return _mqtt_client

        config = _get_config()
        if not config:
            logger.debug("MQTT disabled (MQTT_HOST not set)")
            return None

        _configured = True

        # Capture the event loop reference if we're in the main thread
        # This allows us to schedule async tasks from MQTT callbacks
        try:
            import asyncio
            _main_loop = asyncio.get_running_loop()
        except RuntimeError:
            _main_loop = None

        logger.info(
            "Connecting to MQTT broker %s:%s as user '%s'",
            config["host"],
            config["port"],
            config["username"] or "(anonymous)",
        )

        client = mqtt.Client(protocol=mqtt.MQTTv311)
        if config["username"]:
            client.username_pw_set(config["username"], config["password"])

        # Last will: if the WebUI disappears without a clean disconnect, Home
        # Assistant marks the parent device's status sensor as offline.
        client.will_set(
            f"{config['topic_prefix']}/webui/status",
            "offline",
            qos=1,
            retain=True,
        )

        try:
            client.connect(config["host"], config["port"], keepalive=60)
            client.loop_start()

            # Set up message handler for commands
            client.on_message = _on_message

            _mqtt_client = client
            logger.info("MQTT client connected successfully")
            # Publish WebUI discovery on first connect
            publish_webui_discovery()
            return client
        except Exception as exc:
            logger.error("Failed to connect to MQTT broker: %s", exc)
            _mqtt_client = None
            _configured = False
            return None


def publish_discovery(
    device_id: str, device_name: str, force: bool = False, is_phone: bool = False
) -> bool:
    """Publish HA MQTT Discovery config messages for a device.
    
    Creates device_tracker and sensor entities in Home Assistant via MQTT
    Discovery. Entities are grouped under one HA device per tracker.
    
    Phones (`is_phone=True`) get a deliberately smaller set: just the
    Play/Stop sound buttons. Google's Spot locate path cannot address a
    phone (no canonic UUID, no encrypted identity key), so advertising a
    device_tracker or a Locate now button for one would only ever produce
    failures. The sound action does accept the phone's Android ID in the
    same `canonicId.id` slot trackers use, so ringing works.
    
    Args:
        device_id: Unique device identifier (UUID, or a phone's Android ID)
        device_name: Human-readable device name
        force: If True, re-publish discovery even if already done
        is_phone: Publish the ring-only entity set for an Android phone
        
    Returns:
        True if published successfully, False otherwise
    """
    client = _ensure_client()
    if not client:
        return False

    # Skip if already discovered (unless forced)
    if device_id in _discovered_devices and not force:
        return True

    config = _get_config()
    # Use device_id for MQTT topics (stable across renames), device_name for display
    sanitized = _sanitize_device_id(device_id)
    state_topic = f"{config['topic_prefix']}/{sanitized}/location"
    node_id = f"{config['topic_prefix']}_{sanitized}"
    
    # Register device in the command registry
    _device_registry[sanitized] = {
        "device_id": device_id,
        "device_name": device_name,
        "is_phone": is_phone,
    }

    # Shared device block - groups all entities under one HA device
    # Uses device_name for display, device_id for stable identifier
    device_block = {
        "identifiers": [f"{config['topic_prefix']}_{device_id}"],
        "name": device_name,  # Display name - can be changed without affecting MQTT topics
        "manufacturer": "Google Find My Device",
        "via_device": f"{config['topic_prefix']}_webui",
    }
    if is_phone:
        device_block["model"] = "Android phone (ring only)"

    # Entity configs to publish
    entities = [
        # Device tracker (main location entity)
        {
            "component": "device_tracker",
            "object_id": f"{node_id}_tracker",
            "config": {
                "device": device_block,
                "name": None,  # Use device name
                "unique_id": f"{node_id}_tracker",
                # Do NOT set state_topic here. Home Assistant derives the
                # tracker state (zone name / not_home) from the latitude and
                # longitude in the json_attributes payload. If state_topic is
                # set without a value_template, HA uses the whole JSON payload
                # as the state; that is >255 characters so HA falls back to
                # "unknown". A value_template that returns "not_home" instead
                # overrides zone detection, so leave both out.
                "json_attributes_topic": state_topic,
                "source_type": "gps",
                "icon": "mdi:map-marker",
            },
        },
        # Last location sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_last_location",
            "config": {
                "device": device_block,
                "name": "Last Location",
                "unique_id": f"{node_id}_last_location",
                "state_topic": state_topic,
                "value_template": "{{ value_json.last_location }}",
                "icon": "mdi:map-marker-distance",
            },
        },
        # Last seen sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_last_seen",
            "config": {
                "device": device_block,
                "name": "Last Seen",
                "unique_id": f"{node_id}_last_seen",
                "state_topic": state_topic,
                "value_template": "{{ value_json.last_seen }}",
                "device_class": "timestamp",
                "icon": "mdi:clock-outline",
                "entity_category": "diagnostic",
            },
        },
        # Location status sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_location_status",
            "config": {
                "device": device_block,
                "name": "Location status",
                "unique_id": f"{node_id}_location_status",
                "state_topic": state_topic,
                "value_template": "{{ value_json.location_status }}",
                "icon": "mdi:signal-cellular-outline",
            },
        },
        # Accuracy sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_accuracy",
            "config": {
                "device": device_block,
                "name": "Accuracy",
                "unique_id": f"{node_id}_accuracy",
                "state_topic": state_topic,
                "value_template": "{{ value_json.accuracy }}",
                "unit_of_measurement": "m",
                "device_class": "distance",
                "icon": "mdi:signal",
                "entity_category": "diagnostic",
            },
        },
        # Battery sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_battery",
            "config": {
                "device": device_block,
                "name": "Battery",
                "unique_id": f"{node_id}_battery",
                "state_topic": state_topic,
                "value_template": "{{ value_json.battery_level }}",
                "unit_of_measurement": "%",
                "device_class": "battery",
                "icon": "mdi:battery",
                "entity_category": "diagnostic",
            },
        },
        # Source sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_source",
            "config": {
                "device": device_block,
                "name": "Source",
                "unique_id": f"{node_id}_source",
                "state_topic": state_topic,
                "value_template": "{{ value_json.source }}",
                "icon": "mdi:information-outline",
                "entity_category": "diagnostic",
            },
        },
        # Discarded coarse fix sensor
        {
            "component": "sensor",
            "object_id": f"{node_id}_discarded_coarse_fix",
            "config": {
                "device": device_block,
                "name": "Discarded coarse fix",
                "unique_id": f"{node_id}_discarded_coarse_fix",
                "state_topic": state_topic,
                "value_template": "{{ value_json.discarded_coarse_fix }}",
                "icon": "mdi:alert-circle-outline",
                "entity_category": "diagnostic",
            },
        },
        # Locate now button
        {
            "component": "button",
            "object_id": f"{node_id}_locate_now",
            "config": {
                "device": device_block,
                "name": "Locate now",
                "unique_id": f"{node_id}_locate_now",
                "command_topic": f"{config['topic_prefix']}/{sanitized}/locate_now",
                "icon": "mdi:radar",
            },
        },
        # Play sound button
        {
            "component": "button",
            "object_id": f"{node_id}_play_sound",
            "config": {
                "device": device_block,
                "name": "Play sound",
                "unique_id": f"{node_id}_play_sound",
                "command_topic": f"{config['topic_prefix']}/{sanitized}/play_sound",
                "icon": "mdi:speaker",
            },
        },
        # Stop sound button
        {
            "component": "button",
            "object_id": f"{node_id}_stop_sound",
            "config": {
                "device": device_block,
                "name": "Stop sound",
                "unique_id": f"{node_id}_stop_sound",
                "command_topic": f"{config['topic_prefix']}/{sanitized}/stop_sound",
                "icon": "mdi:speaker-off",
            },
        },
        # Automatic polling interval (number entity)
        {
            "component": "number",
            "object_id": f"{node_id}_poll_interval",
            "config": {
                "device": device_block,
                "name": "Poll interval",
                "unique_id": f"{node_id}_poll_interval",
                "command_topic": f"{config['topic_prefix']}/{sanitized}/poll_interval/set",
                "state_topic": f"{config['topic_prefix']}/{sanitized}/poll_interval",
                "min": 0,
                "max": 86400,  # 24 hours in seconds
                "step": 60,  # 1 minute steps
                "unit_of_measurement": "s",
                "icon": "mdi:timer-outline",
                "entity_category": "config",
            },
        },
    ]

    if is_phone:
        # Ring/stop only - see this function's docstring for why a phone
        # never gets a tracker, sensors, a Locate now button, or the poll
        # interval number (the last two would only ever fail).
        entities = [
            entity for entity in entities
            if entity["object_id"].endswith(("_play_sound", "_stop_sound"))
        ]

    try:
        for entity in entities:
            config_topic = f"homeassistant/{entity['component']}/{entity['object_id']}/config"
            result = client.publish(
                config_topic,
                json.dumps(entity["config"]),
                qos=1,
                retain=True,
            )
            result.wait_for_publish()

        # Subscribe to command topics for this device
        if is_phone:
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/play_sound")
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/stop_sound")
        else:
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/locate_now")
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/play_sound")
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/stop_sound")
            client.subscribe(f"{config['topic_prefix']}/{sanitized}/poll_interval/set")

        # Publish current poll_interval state (trackers only)
        if not is_phone:
            try:
                from webui.forwarders import config_store
                device_cfg = config_store.get_device_config(device_id)
                if device_cfg and "mqtt" in device_cfg:
                    current_interval = device_cfg["mqtt"].get("polling_interval", 300)
                    poll_topic = f"{config['topic_prefix']}/{sanitized}/poll_interval"
                    client.publish(poll_topic, str(current_interval), qos=1, retain=True)
            except Exception as exc:
                logger.debug("Could not publish poll_interval state: %s", exc)

        _discovered_devices.add(device_id)
        logger.info(
            "Published MQTT Discovery config for %s (%d entities)",
            device_name,
            len(entities),
        )
        return True
    except Exception as exc:
        logger.error("Failed to publish MQTT Discovery for %s: %s", device_name, exc)
        return False


def publish_location(
    device_id: str,
    device_name: str,
    latitude: float | None,
    longitude: float | None,
    accuracy: float | None = None,
    last_seen: Any = None,
    battery_level: int | None = None,
    source: str = "poll",
    is_own_report: bool | None = None,
    status: str | None = None,
    status_id: int | None = None,
) -> bool:
    """Publish a tracker location to MQTT.

    On the first publish for a device, also publishes HA MQTT Discovery config
    so Home Assistant automatically creates the device_tracker and sensor
    entities. Subsequent publishes only send the state update.

    Args:
        device_id: Unique device identifier (UUID)
        device_name: Human-readable device name
        latitude: Latitude in decimal degrees
        longitude: Longitude in decimal degrees
        accuracy: Location accuracy in meters (optional)
        last_seen: Timestamp of last sighting (datetime, Unix timestamp, or
            ISO string; default: now)
        battery_level: Battery percentage 0-100 (optional)
        source: Source of location data ("poll" or "locate")
        is_own_report: Whether this is the device's own report (optional)
        status: Location status string (optional)
        status_id: Location status ID (optional)

    Returns:
        True if published successfully, False otherwise
    """
    client = _ensure_client()
    if not client:
        return False

    # Auto-publish discovery config on first publish for this device
    # Always force rediscovery to ensure Home Assistant has the latest config
    publish_discovery(device_id, device_name, force=True)

    config = _get_config()
    topic = f"{config['topic_prefix']}/{_sanitize_device_id(device_id)}/location"
    
    # Compute additional fields
    last_location = _format_last_location(latitude, longitude)
    location_status = _compute_location_status(last_seen)
    # The WebUI does not run an accuracy gate, so it never discards a coarse
    # fix. Say so explicitly instead of publishing the bare placeholder "None"
    # (Home Assistant would show that as a literal, meaningless state).
    discarded_coarse_fix = "Not applicable"

    payload = {
        "device_id": device_id,
        "device_name": device_name,
        "latitude": latitude,
        "longitude": longitude,
        "accuracy": accuracy,
        "last_seen": _to_isoformat(last_seen),
        "battery_level": battery_level,
        "source": source,
        "is_own_report": is_own_report,
        "status": status,
        "status_id": status_id,
        "last_location": last_location,
        "location_status": location_status,
        "discarded_coarse_fix": discarded_coarse_fix,
    }

    # Home Assistant's MQTT device_tracker reads accuracy from the
    # `gps_accuracy` attribute, not `accuracy`. Keep `accuracy` for backwards
    # compatibility, but send `gps_accuracy` as well so the tracker gets the
    # real accuracy instead of HA's 0 m default. Omit it when unknown, since a
    # present-but-invalid value makes HA log a warning.
    if accuracy is not None:
        payload["gps_accuracy"] = accuracy

    try:
        result = client.publish(topic, json.dumps(payload), qos=1, retain=True)
        result.wait_for_publish()
        logger.info("Published location for %s to %s", device_name, topic)
        logger.debug("Location payload: %s", payload)
        return result.rc == mqtt.MQTT_ERR_SUCCESS
    except Exception as exc:
        logger.error("Failed to publish MQTT message for %s: %s", device_name, exc)
        return False


def disconnect() -> None:
    """Disconnect the MQTT client gracefully."""
    global _mqtt_client, _configured
    if _mqtt_client:
        try:
            # Mark the parent WebUI device offline before dropping the
            # connection (the retained online message would otherwise linger).
            cfg = _get_config()
            if cfg:
                status_topic = f"{cfg['topic_prefix']}/webui/status"
                result = _mqtt_client.publish(
                    status_topic, "offline", qos=1, retain=True
                )
                result.wait_for_publish()
        except Exception as exc:
            logger.debug("Error publishing MQTT offline status: %s", exc)
        try:
            _mqtt_client.loop_stop()
            _mqtt_client.disconnect()
            logger.info("MQTT client disconnected")
        except Exception as exc:
            logger.debug("Error during MQTT disconnect: %s", exc)
        _mqtt_client = None
    _configured = False
    _discovered_devices.clear()
    _device_registry.clear()


def _account_status_values() -> dict[str, Any]:
    """Read the current Google account/auth state from the WebUI stores.

    Imports are deferred so ``mqtt_publisher`` can still be imported by the CLI
    and the unit tests without booting the whole web app. Any failure degrades
    to "Sign in required" instead of breaking the MQTT publisher.
    """
    status: dict[str, Any] = {
        "logged_in": False,
        "username": None,
        "shared_key_ready": False,
        "auth_store_ok": True,
        "diagnostics": {},
    }

    try:
        from webui import demo_mode

        if demo_mode.is_demo_mode():
            from webui import demo_data

            demo = demo_data.demo_auth_status()
            status.update({
                "logged_in": bool(demo.get("logged_in")),
                "username": demo.get("username"),
                "shared_key_ready": bool(demo.get("shared_key_ready")),
                "diagnostics": {
                    item["name"]: bool(item["present"])
                    for item in demo.get("diagnostics", [])
                },
            })
        else:
            from Auth.token_cache import get_cached_value, last_load_ok
            from webui.auth_state import is_logged_in

            keys = ["username", "aas_token", "fcm_credentials", "shared_key", "owner_key"]
            status.update({
                "logged_in": is_logged_in(),
                "username": get_cached_value("username"),
                "shared_key_ready": get_cached_value("shared_key") is not None,
                "auth_store_ok": last_load_ok(),
                "diagnostics": {key: get_cached_value(key) is not None for key in keys},
            })
    except Exception as exc:  # noqa: BLE001 - status must never break publishing
        logger.debug("Could not read Google account status: %s", exc)

    queue_waiting: int | None = None
    try:
        from webui.deps import query_gate

        queue_waiting = query_gate.waiting
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not read Google API queue depth: %s", exc)

    username = status.get("username")
    logged_in = bool(status.get("logged_in"))
    shared_key_ready = bool(status.get("shared_key_ready"))
    auth_store_ok = bool(status.get("auth_store_ok"))

    if not logged_in:
        state = "Sign in required"
    elif not shared_key_ready:
        state = f"{username} (E2EE confirmation required)" if username else "E2EE confirmation required"
    else:
        state = username or "Signed in"

    diagnostics = status.get("diagnostics") or {}
    attributes: dict[str, Any] = {
        "signed_in": logged_in,
        "username": username,
        "shared_key_ready": shared_key_ready,
        "auth_store_ok": auth_store_ok,
        "needs_sign_in": not logged_in or not auth_store_ok,
        "needs_e2ee_confirmation": logged_in and not shared_key_ready,
        "api_queue_waiting": queue_waiting,
    }
    attributes.update({
        f"{name}_present": bool(present) for name, present in diagnostics.items()
    })

    return {"state": state, "attributes": attributes}


def publish_account_status() -> bool:
    """Publish the Google account/auth status for the WebUI device.

    State topic carries the email (or a "Sign in required" message); the
    attributes topic carries the per-credential presence flags and the current
    Google API queue depth, so the Config page's diagnostics are visible in HA.
    """
    client = _ensure_client()
    if not client:
        return False

    config = _get_config()
    topic = f"{config['topic_prefix']}/webui/google_account"
    info = _account_status_values()

    try:
        client.publish(topic, info["state"], qos=1, retain=True).wait_for_publish()
        client.publish(
            f"{topic}/attributes",
            json.dumps(info["attributes"]),
            qos=1,
            retain=True,
        ).wait_for_publish()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to publish Google account status: %s", exc)
        return False


def publish_webui_discovery() -> bool:
    """Publish HA MQTT Discovery config for the WebUI itself.

    Creates a parent device in HA that all trackers link to via via_device.
    The payload uses HA's device-discovery schema: the device info lives under
    ``device``, the entities under ``components`` (each needs a ``platform``),
    and an ``origin`` block is required. The previous flat payload was rejected
    by HA ("not a valid option at 'identifiers'").

    Should be called once on startup.

    Returns:
        True if published successfully, False otherwise
    """
    client = _ensure_client()
    if not client:
        return False

    config = _get_config()
    node_id = f"{config['topic_prefix']}_webui"
    status_topic = f"{config['topic_prefix']}/webui/status"
    account_topic = f"{config['topic_prefix']}/webui/google_account"

    # Get WebUI version if available
    webui_version = os.getenv("WEBUI_VERSION", "dev")
    webui_url = os.getenv("WEBUI_URL") or (
        f"http://{os.getenv('HOST', 'localhost')}:{os.getenv('PORT', '8080')}"
    )

    device_config = {
        "device": {
            "identifiers": [node_id],
            "name": "Google Find My Tools WebUI+MQTT",
            "manufacturer": "Google Find My Tools",
            "model": "WebUI+MQTT",
            "sw_version": webui_version,
            "configuration_url": webui_url,
        },
        "origin": {
            "name": "Google Find My Tools WebUI+MQTT",
            "sw_version": webui_version,
        },
        "components": {
            "status": {
                "platform": "binary_sensor",
                "name": "WebUI",
                "unique_id": f"{node_id}_status",
                "state_topic": status_topic,
                "payload_on": "online",
                "payload_off": "offline",
                "device_class": "connectivity",
                "entity_category": "diagnostic",
                "icon": "mdi:web-check",
            },
            "google_account": {
                "platform": "sensor",
                "name": "Google account",
                "unique_id": f"{node_id}_google_account",
                "state_topic": account_topic,
                "json_attributes_topic": f"{account_topic}/attributes",
                "icon": "mdi:account-google",
                # No entity_category: HA's sensor platform only accepts
                # "diagnostic", not "config". Leaving it unset keeps the
                # sensor in the device's main Sensors section where it is
                # visible without expanding Diagnostic.
            },
        },
    }

    try:
        config_topic = f"homeassistant/device/{node_id}/config"
        result = client.publish(
            config_topic,
            json.dumps(device_config),
            qos=1,
            retain=True,
        )
        result.wait_for_publish()

        # Mark the parent device online. The MQTT last will flips this to
        # "offline" if the WebUI goes away unexpectedly.
        client.publish(status_topic, "online", qos=1, retain=True)

        logger.info("Published MQTT Discovery config for WebUI")
        return True
    except Exception as exc:
        logger.error("Failed to publish MQTT Discovery for WebUI: %s", exc)
        return False


def rediscover_all_devices(device_ids: list[str], device_names: dict[str, str]) -> int:
    """Force re-publish discovery configs for multiple devices.
    
    Useful after HA restart or when entities need to be re-registered.
    
    Args:
        device_ids: List of device IDs to rediscover
        device_names: Dict mapping device_id -> device_name
        
    Returns:
        Number of devices successfully rediscovered
    """
    count = 0
    for device_id in device_ids:
        device_name = device_names.get(device_id)
        if device_name and publish_discovery(device_id, device_name, force=True):
            count += 1
    return count

"""MQTT polling scheduler for automatic location updates.

This module provides automatic polling for devices with MQTT enabled,
independent of the forwarding scheduler. It allows users to get regular
location updates without needing to configure forwarding endpoints.
"""

import asyncio
import logging
import os
import time
from typing import Any

from webui import device_location_store
from webui.deps import locate_device
from webui.forwarders import config_store

logger = logging.getLogger(__name__)

# Track active polling tasks
_polling_tasks: dict[str, asyncio.Task] = {}

# Publishes the WebUI's Google account/auth status even when no tracker is
# being polled (e.g. before the first device is set up, or after sign-out).
_account_status_task: asyncio.Task | None = None
_ACCOUNT_STATUS_INTERVAL_S = 60


def get_mqtt_poll_config(canonic_id: str) -> dict[str, Any]:
    """Get MQTT polling configuration for a device.
    
    Returns:
        Dict with keys:
        - enabled: bool - whether MQTT polling is enabled
        - interval: int - polling interval in seconds (default: 300 = 5 minutes)
    """
    device_cfg = config_store.get_device_config(canonic_id)
    if not device_cfg:
        return {"enabled": False, "interval": 300}
    
    mqtt_cfg = device_cfg.get("mqtt", {})
    return {
        "enabled": mqtt_cfg.get("polling_enabled", False),
        "interval": max(60, mqtt_cfg.get("polling_interval", 300)),  # Minimum 1 minute
    }


def set_mqtt_poll_config(canonic_id: str, enabled: bool, interval: int = 300) -> None:
    """Set MQTT polling configuration for a device.
    
    Args:
        canonic_id: Device identifier
        enabled: Whether to enable MQTT polling
        interval: Polling interval in seconds (minimum 60)
    """
    device_cfg = config_store.get_device_config(canonic_id)
    if not device_cfg:
        logger.warning("Cannot set MQTT poll config: device %s not found", canonic_id)
        return
    
    if "mqtt" not in device_cfg:
        device_cfg["mqtt"] = {}
    
    device_cfg["mqtt"]["polling_enabled"] = enabled
    device_cfg["mqtt"]["polling_interval"] = max(60, interval)
    
    config_store.set_device_config(canonic_id, device_cfg)
    logger.info(
        "MQTT polling %s for %s (interval: %ds)",
        "enabled" if enabled else "disabled",
        canonic_id,
        device_cfg["mqtt"]["polling_interval"],
    )


async def _poll_device(canonic_id: str) -> None:
    """Poll a device for location and publish to MQTT.
    
    This runs in a loop, polling at the configured interval.
    """
    device_cfg = config_store.get_device_config(canonic_id)
    if not device_cfg:
        logger.warning("MQTT poller: device %s not found", canonic_id)
        return
    
    display_name = device_cfg.get("display_name", canonic_id)
    logger.info("MQTT poller started for %s", display_name)
    
    first_poll = True
    try:
        while True:
            # Get current config (in case it changed)
            config = get_mqtt_poll_config(canonic_id)
            
            if not config["enabled"]:
                logger.info("MQTT polling disabled for %s, stopping poller", display_name)
                break
            
            # Poll for location. The first pass runs immediately at startup
            # rather than waiting one interval, so a previously-set poll
            # interval refreshes the stored location as soon as the app is up.
            poll_failed = False
            if first_poll:
                logger.info("MQTT poller: running initial poll for %s", display_name)
            try:
                locations = await locate_device(canonic_id, display_name)
                
                if locations:
                    # Update device_location_store so WebUI sees the new location
                    try:
                        device_location_store.set_last_location(canonic_id, locations, int(time.time()))
                    except Exception as exc:
                        logger.warning("MQTT poller: failed to update device_location_store for %s: %s", display_name, exc)
                    
                    # Publish to MQTT
                    try:
                        from mqtt_publisher import publish_location
                        
                        latest = locations[0]
                        publish_location(
                            canonic_id,
                            display_name,
                            latest.get("latitude"),
                            latest.get("longitude"),
                            latest.get("accuracy"),
                            latest.get("time"),
                            latest.get("battery_level"),
                            "poll",
                            latest.get("is_own_report"),
                            latest.get("status"),
                            latest.get("status_id"),
                        )
                        logger.debug("MQTT poller: published location for %s", display_name)
                    except Exception as exc:
                        logger.warning("MQTT poller: failed to publish location for %s: %s", display_name, exc)
                else:
                    if first_poll:
                        logger.info("MQTT poller: initial poll found no location for %s", display_name)
                    else:
                        logger.debug("MQTT poller: no location found for %s", display_name)
            
            except Exception as exc:
                poll_failed = True
                logger.warning("MQTT poller: locate failed for %s: %s", display_name, exc)
            
            first_poll = False
            # Wait for next poll. After a failure retry sooner than the full
            # interval (auth/session may still be settling right after start).
            delay = min(60, config["interval"]) if poll_failed else config["interval"]
            await asyncio.sleep(delay)
    
    except asyncio.CancelledError:
        logger.info("MQTT poller cancelled for %s", display_name)
        raise


def start_mqtt_polling(canonic_id: str) -> None:
    """Start MQTT polling for a device.
    
    If polling is already running for this device, it will be cancelled and restarted.
    """
    # Cancel existing task if any
    if canonic_id in _polling_tasks:
        existing = _polling_tasks[canonic_id]
        if not existing.done():
            existing.cancel()
    
    # Check if polling is enabled
    config = get_mqtt_poll_config(canonic_id)
    if not config["enabled"]:
        logger.debug("MQTT polling not enabled for %s", canonic_id)
        return
    
    # Start new polling task
    task = asyncio.create_task(_poll_device(canonic_id))
    _polling_tasks[canonic_id] = task
    logger.info("Started MQTT polling for %s (interval: %ds)", canonic_id, config["interval"])


def stop_mqtt_polling(canonic_id: str) -> None:
    """Stop MQTT polling for a device."""
    if canonic_id in _polling_tasks:
        task = _polling_tasks[canonic_id]
        if not task.done():
            task.cancel()
        del _polling_tasks[canonic_id]
        logger.info("Stopped MQTT polling for %s", canonic_id)


def stop_all_polling() -> None:
    """Stop all MQTT polling tasks."""
    for canonic_id in list(_polling_tasks.keys()):
        stop_mqtt_polling(canonic_id)
    stop_account_status_publisher()


async def _account_status_loop() -> None:
    """Keep the HA "Google account" sensor in sync with the auth store."""
    while True:
        try:
            from mqtt_publisher import publish_account_status
            from webui import ha_addon

            # In an add-on the broker details come from the Supervisor and can
            # legitimately be missing on the first pass (Mosquitto is still
            # booting). Retry off-loop so a slow Supervisor never stalls this
            # periodic task.
            if not os.environ.get("MQTT_HOST"):
                await asyncio.to_thread(ha_addon.ensure_mqtt_configured)

            publish_account_status()
        except Exception as exc:  # noqa: BLE001 - a publish failure must not kill the loop
            logger.debug("MQTT account status publish failed: %s", exc)
        await asyncio.sleep(_ACCOUNT_STATUS_INTERVAL_S)


def start_account_status_publisher() -> None:
    """Start the periodic Google-account-status publisher (idempotent)."""
    global _account_status_task
    if _account_status_task is not None and not _account_status_task.done():
        return
    _account_status_task = asyncio.create_task(_account_status_loop())
    logger.info(
        "Started MQTT account-status publisher (every %ds)",
        _ACCOUNT_STATUS_INTERVAL_S,
    )


def stop_account_status_publisher() -> None:
    """Stop the periodic Google-account-status publisher."""
    global _account_status_task
    if _account_status_task is not None:
        if not _account_status_task.done():
            _account_status_task.cancel()
        _account_status_task = None


async def start_all_enabled() -> None:
    """Start MQTT polling for all devices with polling enabled.
    
    Called during application startup.
    """
    from webui.forwarders.config_store import all_devices

    # Runs regardless of how many devices exist, so the WebUI's Google
    # account sensor is populated even before any tracker is configured.
    start_account_status_publisher()

    devices = all_devices()
    logger.info("MQTT poller startup: found %d devices", len(devices))
    started = 0
    
    for canonic_id, device_cfg in devices.items():
        config = get_mqtt_poll_config(canonic_id)
        display_name = device_cfg.get("display_name", canonic_id)
        logger.debug("MQTT poller checking device %s: enabled=%s, interval=%s", 
                    display_name, config["enabled"], config["interval"])
        if config["enabled"]:
            start_mqtt_polling(canonic_id)
            started += 1
    
    if started > 0:
        logger.info("Started MQTT polling for %d devices", started)
    else:
        logger.info("No devices with MQTT polling enabled")

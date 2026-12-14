"""Home Assistant add-on option handling.

Home Assistant writes an add-on's saved options to `/data/options.json`; it
does not turn them into environment variables. The app reads its settings
from environment variables (see webui/config.py and the root
mqtt_publisher.py), so this module bridges the two before config.py evaluates
anything.

Only runs inside an add-on (`SUPERVISOR_TOKEN` is set by the Supervisor).
The standalone Docker image and local dev are untouched.

MQTT broker details are not add-on options: `services: [mqtt:want]` in
config.yaml makes the Supervisor provide Home Assistant's own MQTT broker.
Historically that meant MQTT_HOST/MQTT_PORT/MQTT_USERNAME/MQTT_PASSWORD
environment variables; current Supervisors also expose the same data at
`http://supervisor/services/mqtt`, which is used as a fallback so an add-on
install works either way. `mqtt_enabled: false` is a manual opt-out.
"""

import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger("webui.ha_addon")

_OPTIONS_PATH = os.environ.get("GFMT_ADDON_OPTIONS_PATH", "/data/options.json")
_MQTT_SERVICE_URL = os.environ.get(
    "GFMT_SUPERVISOR_MQTT_URL", "http://supervisor/services/mqtt"
)
_SUPERVISOR_TIMEOUT_S = 3

# What happened at import time, replayed by main.py once logging is set up -
# logging calls made here are dropped, because logging.basicConfig only runs
# when webui.main is imported (which happens after this module).
_status: dict = {}

# The app's own env vars, in the order the Supervisor's service payload lists
# them. An already-set env var always wins - that lets `docker run --env`
# style overrides keep working even if someone reuses the add-on image.
_MQTT_ENV_MAP = {
    "host": "MQTT_HOST",
    "port": "MQTT_PORT",
    "username": "MQTT_USERNAME",
    "password": "MQTT_PASSWORD",
}


def is_addon() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def _load_options() -> dict:
    try:
        with open(_OPTIONS_PATH, encoding="utf-8") as f:
            options = json.load(f)
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return options if isinstance(options, dict) else {}


def _supervisor_mqtt_config() -> dict:
    """Fetch Home Assistant's MQTT broker details from the Supervisor.

    Best effort: returns {} when the MQTT integration isn't configured, the
    Supervisor is unreachable, or the response is unexpected. Called once at
    import time, so the timeout is deliberately short.
    """
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return {}
    request = urllib.request.Request(
        _MQTT_SERVICE_URL, headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=_SUPERVISOR_TIMEOUT_S) as resp:
            payload = json.loads(resp.read())
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        return {}
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not data.get("host"):
        return {}
    return data


def _apply_mqtt_service() -> None:
    """Fill in MQTT_* from Home Assistant's MQTT integration."""
    if os.environ.get("MQTT_HOST", "").strip():
        _status["mqtt"] = ("info", "Using MQTT broker from the add-on environment")
        return  # already provided (Supervisor env injection or an override)
    data = _supervisor_mqtt_config()
    if not data:
        _status["mqtt"] = (
            "warning",
            "No MQTT broker from Home Assistant - MQTT publishing is disabled. "
            "Install the Mosquitto broker app (Settings > Apps) and configure the "
            "MQTT integration, then restart this app.",
        )
        return
    for key, env_name in _MQTT_ENV_MAP.items():
        value = data.get(key)
        if value is not None and value != "":
            os.environ[env_name] = str(value)
    if data.get("ssl"):
        # mqtt_publisher.py has no TLS flag of its own; a TLS broker on the
        # default plaintext port would otherwise fail to connect silently.
        _status["mqtt"] = (
            "warning",
            f"Home Assistant's MQTT broker at {data['host']} uses TLS, but this app's "
            "MQTT client connects without TLS - MQTT may fail to connect",
        )
        return
    _status["mqtt"] = (
        "info",
        f"Using Home Assistant's MQTT broker at {data['host']}:{data.get('port', 1883)}",
    )


def log_startup_status() -> None:
    """Log what apply_addon_options() decided, now that logging is configured."""
    if not is_addon():
        return
    level, message = _status.get("mqtt", ("info", "MQTT not configured"))
    getattr(logger, level)(message)


def ensure_mqtt_configured() -> bool:
    """Retry the Supervisor MQTT lookup and report whether a broker is known.

    The Mosquitto add-on registers its broker with the Supervisor, and both
    apps boot in parallel, so the import-time lookup in apply_addon_options()
    can legitimately find nothing on a fresh Home Assistant start. The poller
    calls this every cycle; a ``True`` return means the broker details were
    filled in just now and the next publish will connect.

    A no-op outside an add-on, when MQTT_* is already known, or when the user
    turned MQTT off in the add-on options.
    """
    if not is_addon() or os.environ.get("MQTT_HOST", "").strip():
        return False
    if not _load_options().get("mqtt_enabled", True):
        return False
    _apply_mqtt_service()
    configured = bool(os.environ.get("MQTT_HOST", "").strip())
    if configured:
        logger.info("Home Assistant's MQTT broker is now available")
    return configured


def apply_addon_options(options: dict | None = None) -> dict:
    """Map add-on options onto the env vars the app already reads.

    `options` is only passed by tests; in production it's loaded from
    /data/options.json. Returns the options that were applied (empty outside
    an add-on or when the file is missing/unreadable), which keeps this easy
    to unit test without touching the real environment.
    """
    if options is None:
        if not is_addon():
            return {}
        options = _load_options()
    if not isinstance(options, dict):
        return {}

    if options.get("mqtt_enabled", True):
        # Apply custom MQTT connection details from add-on options first.
        # These override the Supervisor's service lookup, so users with an
        # external MQTT broker don't need HA's MQTT integration.
        custom_host = str(options.get("mqtt_host") or "").strip()
        if custom_host:
            os.environ["MQTT_HOST"] = custom_host
            port = options.get("mqtt_port")
            if port:
                os.environ["MQTT_PORT"] = str(port)
            username = str(options.get("mqtt_username") or "").strip()
            if username:
                os.environ["MQTT_USERNAME"] = username
            password = str(options.get("mqtt_password") or "")
            if password:
                os.environ["MQTT_PASSWORD"] = password
            _status["mqtt"] = (
                "info",
                f"Using MQTT broker from add-on options: {custom_host}:{port or 1883}",
            )
        else:
            # No custom host - try Home Assistant's MQTT integration.
            _apply_mqtt_service()
        # Let an explicitly configured prefix win over the default. Strip the
        # slashes here; mqtt_publisher.py also strips them, but doing it once
        # keeps the value readable in logs.
        prefix = str(options.get("mqtt_topic_prefix") or "").strip().strip("/")
        if prefix:
            os.environ["MQTT_TOPIC_PREFIX"] = prefix
    else:
        # Explicit opt-out beats anything the Supervisor may have injected.
        os.environ["MQTT_HOST"] = ""
        _status["mqtt"] = ("info", "MQTT disabled by the mqtt_enabled add-on option")

    return options


# Apply at import: webui/config.py imports this module before reading any
# env vars. Without the add-on marker this is a single getenv().
apply_addon_options()

#
#  GoogleFindMyTools - A set of tools to interact with the Google Find My API
#  Copyright © 2024 Leon Böttger. All rights reserved.
#
"""Ring an Android phone through Google's private FMD gRPC service.

Phones are not Spot devices. They have no usable canonic id on the Nova API,
which is why the tracker sound path 500s for them. Find Hub instead calls
``FmdApiService.ListDevices`` to discover phones and ``ExecuteAction`` to
ring one, keyed by Android ID.

Two details from reversing Find Hub are load-bearing:

* The full ``DeviceIdentifier`` returned by ListDevices must be echoed back
  verbatim. Rebuilding one from just the Android ID gets a bare INTERNAL.
* The request's metadata carries the account's *persistent* FCM registration
  token. The ring lives only as long as that reply channel, so a fresh
  throwaway listener would stop the ring as soon as it disconnected. We send
  the stored token and never tear anything down.
"""

import logging

from Auth.fcm_receiver import FcmReceiver
from FmdApi.fmd_proto import (
    FMD_METADATA_TYPE,
    encode_bool_field,
    encode_message_field,
    encode_string_field,
    encode_varint_field,
    find_device_identifier,
)
from FmdApi.fmd_request import fmd_request
from NovaApi.util import generate_random_uuid

logger = logging.getLogger(__name__)

# A stable per-process client id, sent in every Metadata message (Find Hub's
# Lgdo.a). Distinct from the per-request UUID.
_FMD_CLIENT_UUID = generate_random_uuid()

# Action oneof cases, from MakeSoundActionHandler. Only these two are
# expressible here - see FmdApi/fmd_proto.py's module docstring.
_ACTION_MAKE_SOUND = 1
_ACTION_STOP_SOUND = 5


def build_metadata(request_uuid: str, *, fcm_token: str | None = None) -> bytes:
    """Encode a Metadata message.

    ListDevices sends just the type/request/client fields; ExecuteAction adds
    the FCM token (field 4) and the trailing boolean (field 6).
    """
    parts = [
        encode_varint_field(1, FMD_METADATA_TYPE),
        encode_string_field(2, request_uuid),
        encode_string_field(3, _FMD_CLIENT_UUID),
    ]
    if fcm_token is not None:
        # Metadata.gcm_registration_id = Token { string token = 1; }
        parts.append(encode_message_field(4, encode_string_field(1, fcm_token)))
        parts.append(encode_bool_field(6, True))
    return b"".join(parts)


def build_list_devices_request(request_uuid: str | None = None) -> bytes:
    """Encode ListDevicesRequest { Metadata metadata = 1; }."""
    metadata = build_metadata(request_uuid or generate_random_uuid())
    return encode_message_field(1, metadata)


def build_execute_action_request(
    identifier: bytes,
    should_start: bool,
    fcm_token: str,
    request_uuid: str | None = None,
) -> bytes:
    """Encode ExecuteActionRequest for a make-sound or stop-sound action.

    *identifier* must be the exact bytes ListDevices returned.
    """
    action_field = _ACTION_MAKE_SOUND if should_start else _ACTION_STOP_SOUND
    # Empty message: Action { make_sound = 1; } or Action { stop_sound = 5; }
    action = encode_message_field(action_field, b"")
    metadata = build_metadata(
        request_uuid or generate_random_uuid(),
        fcm_token=fcm_token,
    )
    return b"".join([
        encode_message_field(1, identifier),
        encode_message_field(2, action),
        encode_message_field(3, metadata),
    ])


def list_devices() -> bytes:
    """Call FMD ListDevices and return the raw response message bytes."""
    return fmd_request("ListDevices", build_list_devices_request())


def ring_phone(android_id: int, should_start: bool) -> dict:
    """Start or stop the sound on the phone with *android_id*.

    Raises RuntimeError (or DeviceIdentifierNotFound) on failure - callers in
    the web UI/MQTT layers surface that as the button's error status.
    """
    android_id = int(android_id)
    if android_id <= 0:
        raise ValueError(f"Invalid Android ID for phone ring: {android_id!r}")

    # Crawl the account's phone list first: ExecuteAction needs the complete
    # identifier, which only ListDevices knows (including its device type and
    # any subfields this client does not model).
    response = list_devices()
    identifier = find_device_identifier(response, android_id)

    # get_fcm_token() returns the account's existing long-lived registration
    # and keeps its listener alive. Do not unregister/stop anything here.
    fcm_token = FcmReceiver().get_fcm_token()

    request = build_execute_action_request(identifier, should_start, fcm_token)
    fmd_request("ExecuteAction", request)

    action = "start" if should_start else "stop"
    logger.info("FMD: requested sound %s for Android ID %s (%d-byte identifier)",
                action, android_id, len(identifier))
    return {"ok": True, "should_start": should_start}

#
#  GoogleFindMyTools - A set of tools to interact with the Google Find My API
#  Copyright © 2024 Leon Böttger. All rights reserved.
#

import logging

from Auth.fcm_receiver import FcmReceiver
from NovaApi.ExecuteAction.PlaySound.sound_request import create_sound_request
from NovaApi.nova_request import nova_request
from NovaApi.scopes import NOVA_ACTION_API_SCOPE

logger = logging.getLogger(__name__)


def _android_id(value) -> int | None:
    """Return *value* as an Android ID, or None when it isn't one.

    Phones have no canonic id in the live device list, so the web UI/decoder
    uses the phone's decimal Android ID as its device id. Tracker canonic ids
    are UUIDs, which this rejects.
    """
    text = str(value).strip()
    if not text.isdigit() or len(text) > 19:
        return None
    number = int(text)
    if number <= 0 or number > 2**63 - 1:
        return None
    return number


def play_sound(canonic_device_id, should_start, is_phone=None):
    """Start/stop a device's sound.

    Trackers go through Nova's Spot action API. Phones live on a completely
    different gRPC backend (see FmdApi/fmd_client.py) and are keyed by Android
    ID, so they must not be sent to Nova - that is what produced the 500.
    ``is_phone`` is passed in by MQTT (which knows from discovery); otherwise
    a decimal Android ID is treated as a phone.
    """
    android_id = _android_id(canonic_device_id)
    if is_phone is None:
        is_phone = android_id is not None

    if is_phone:
        if android_id is None:
            raise ValueError(
                f"Phone {canonic_device_id!r} has no Android ID to ring - "
                "expected the phone's decimal Android ID as its device id"
            )
        from FmdApi.fmd_client import ring_phone
        return ring_phone(android_id, should_start)

    gcm_registration_id = FcmReceiver().get_fcm_token()

    hex_payload = create_sound_request(should_start, canonic_device_id, gcm_registration_id)
    nova_request(NOVA_ACTION_API_SCOPE, hex_payload)

    return {"ok": True, "should_start": should_start}

"""Wire format and routing for the FMD phone-ring backend.

Nothing here talks to Google: paho/MQTT is not involved, and the FMD
transport is faked at FmdApi.fmd_client.fmd_request. The encoders, metadata
and identifier-echo logic are the real implementations.
"""

import pytest

from FmdApi import fmd_client
from FmdApi.fmd_proto import (
    DeviceIdentifierNotFound,
    encode_message_field,
    encode_string_field,
    encode_varint,
    encode_varint_field,
    find_device_identifier,
    iter_fields,
)
from NovaApi.ExecuteAction.PlaySound import sound_action

ANDROID_ID = 3827196246389519543


def _fields(data):
    """field number -> list of (wire_type, value), for concise assertions."""
    result = {}
    for field_number, wire_type, value in iter_fields(data):
        result.setdefault(field_number, []).append((wire_type, value))
    return result


def _one(data, field_number):
    wire_type, value = _fields(data)[field_number][0]
    return value


def _android_id_message(android_id: int) -> bytes:
    # AndroidId also carries an extra submessage Find Hub sets; keeping it
    # here guards the "echo everything" property.
    return encode_varint_field(1, android_id) + encode_message_field(2, encode_string_field(1, "extra"))


def _device_identifier(android_id: int) -> bytes:
    return encode_message_field(1, _android_id_message(android_id)) + encode_varint_field(2, 2)


def _device_entry(identifier: bytes, name: str) -> bytes:
    return encode_message_field(1, identifier) + encode_string_field(2, name)


def _list_devices_response(*entries: bytes) -> bytes:
    # The exact top-level field number does not matter to the parser: it
    # walks every nested message. Field 1 is a plausible repeated devices
    # field.
    return b"".join(encode_message_field(1, entry) for entry in entries)


# --- wire helpers -------------------------------------------------------

@pytest.mark.parametrize("value", [0, 1, 127, 128, 300, 2**32, 2**63 - 1, ANDROID_ID])
def test_varint_round_trip(value):
    from FmdApi.fmd_proto import decode_varint

    encoded = encode_varint(value)
    assert decode_varint(encoded, 0) == (value, len(encoded))


def test_negative_varint_is_rejected():
    with pytest.raises(ValueError):
        encode_varint(-1)


def test_iter_fields_skips_fixed_width_and_keeps_lengths():
    payload = (
        encode_varint_field(1, 2)
        + encode_string_field(2, "hello")
        + encode_message_field(3, b"\x08\x01")
    )
    assert list(iter_fields(payload)) == [
        (1, 0, 2),
        (2, 2, b"hello"),
        (3, 2, b"\x08\x01"),
    ]


# --- request builders ---------------------------------------------------

def test_list_devices_request_has_the_list_metadata():
    request = fmd_client.build_list_devices_request(request_uuid="req-1")
    metadata = _one(request, 1)
    fields = _fields(metadata)

    assert _one(metadata, 1) == 2
    assert _one(metadata, 2) == b"req-1"
    assert _one(metadata, 3) == fmd_client._FMD_CLIENT_UUID.encode()
    # ListDevices does not carry the FCM token or the trailing bool.
    assert 4 not in fields
    assert 6 not in fields


def test_list_devices_requests_get_a_fresh_uuid_each():
    assert fmd_client.build_list_devices_request() != fmd_client.build_list_devices_request()


@pytest.mark.parametrize("should_start, action_field", [(True, 1), (False, 5)])
def test_execute_action_request_echoes_identifier_and_encodes_action(should_start, action_field):
    identifier = _device_identifier(ANDROID_ID)
    request = fmd_client.build_execute_action_request(
        identifier, should_start, "fcm-token", request_uuid="req-1"
    )

    assert _one(request, 1) == identifier

    action = _one(request, 2)
    assert action == encode_message_field(action_field, b"")

    metadata = _one(request, 3)
    assert _one(metadata, 1) == 2
    assert _one(metadata, 2) == b"req-1"
    assert _one(metadata, 3) == fmd_client._FMD_CLIENT_UUID.encode()
    # Metadata.gcm_registration_id = Token { string token = 1; }
    assert _one(_one(metadata, 4), 1) == b"fcm-token"
    assert _one(metadata, 6) == 1


def test_execute_action_metadata_does_not_leak_the_token_into_other_fields():
    request = fmd_client.build_execute_action_request(
        _device_identifier(ANDROID_ID), True, "fcm-token", request_uuid="req-1"
    )
    metadata = _one(request, 3)
    assert b"fcm-token" not in _one(metadata, 2)
    assert b"fcm-token" not in _one(metadata, 3)


# --- ListDevices response parsing --------------------------------------

def test_find_device_identifier_returns_the_message_verbatim():
    wanted = _device_identifier(ANDROID_ID)
    other = _device_identifier(1111111111111111111)
    response = _list_devices_response(
        _device_entry(other, "Other phone"),
        _device_entry(wanted, "Pixel 11 Pro XL"),
    )

    assert find_device_identifier(response, ANDROID_ID) == wanted


def test_find_device_identifier_preserves_unmodelled_subfields():
    wanted = _device_identifier(ANDROID_ID)
    response = _list_devices_response(_device_entry(wanted, "Pixel"))

    identifier = find_device_identifier(response, ANDROID_ID)
    assert identifier == wanted
    # The extra AndroidId subfield was not dropped by the echo.
    assert _fields(_one(identifier, 1))[2][0][1] == encode_string_field(1, "extra")


def test_find_device_identifier_raises_for_unknown_phone():
    response = _list_devices_response(_device_entry(_device_identifier(111), "Other"))

    with pytest.raises(DeviceIdentifierNotFound):
        find_device_identifier(response, ANDROID_ID)


def test_find_device_identifier_ignores_unrelated_messages_that_contain_the_number():
    # A random length-delimited field whose payload happens to start with a
    # matching varint must not be mistaken for the identifier: the AndroidId
    # message is the child of DeviceIdentifier, not of the outer response.
    noise = encode_message_field(9, encode_varint_field(1, ANDROID_ID))
    wanted = _device_identifier(ANDROID_ID)
    response = _list_devices_response(_device_entry(wanted, "Pixel")) + noise

    assert find_device_identifier(response, ANDROID_ID) == wanted


# --- ring orchestration -------------------------------------------------

@pytest.fixture
def fmd(monkeypatch):
    calls = []

    def _request(method, payload):
        calls.append((method, payload))
        if method == "ListDevices":
            return _list_devices_response(_device_entry(_device_identifier(ANDROID_ID), "Pixel"))
        return b""

    class _Receiver:
        def get_fcm_token(self):
            return "fcm-token"

    monkeypatch.setattr(fmd_client, "fmd_request", _request)
    monkeypatch.setattr(fmd_client, "FcmReceiver", _Receiver)
    return calls


def test_ring_phone_lists_then_executes_the_echoed_identifier(fmd):
    result = fmd_client.ring_phone(ANDROID_ID, True)

    assert result == {"ok": True, "should_start": True}
    assert [method for method, _ in fmd] == ["ListDevices", "ExecuteAction"]
    request = fmd[1][1]
    assert _one(request, 1) == _device_identifier(ANDROID_ID)
    assert _one(request, 2) == encode_message_field(1, b"")
    assert _one(_one(_one(request, 3), 4), 1) == b"fcm-token"


def test_ring_phone_stop_uses_the_stop_action(fmd):
    fmd_client.ring_phone(ANDROID_ID, False)

    request = fmd[1][1]
    assert _one(request, 2) == encode_message_field(5, b"")


def test_ring_phone_rejects_an_invalid_android_id(fmd):
    with pytest.raises(ValueError):
        fmd_client.ring_phone(0, True)
    assert fmd == []


# --- sound_action routing ----------------------------------------------

def test_play_sound_routes_numeric_ids_to_fmd(monkeypatch):
    sent = []
    monkeypatch.setattr("FmdApi.fmd_client.ring_phone", lambda android_id, start: sent.append((android_id, start)) or {"ok": True})
    monkeypatch.setattr(sound_action, "nova_request", lambda *a: pytest.fail("phone must not go to Nova"))

    assert sound_action.play_sound(str(ANDROID_ID), True) == {"ok": True}
    assert sent == [(ANDROID_ID, True)]


def test_play_sound_explicit_phone_flag_routes_to_fmd(monkeypatch):
    sent = []
    monkeypatch.setattr("FmdApi.fmd_client.ring_phone", lambda android_id, start: sent.append((android_id, start)) or {"ok": True})
    monkeypatch.setattr(sound_action, "nova_request", lambda *a: pytest.fail("phone must not go to Nova"))

    sound_action.play_sound(str(ANDROID_ID), False, is_phone=True)
    assert sent == [(ANDROID_ID, False)]


def test_play_sound_phone_without_an_android_id_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(sound_action, "nova_request", lambda *a: pytest.fail("phone must not go to Nova"))

    with pytest.raises(ValueError, match="Android ID"):
        sound_action.play_sound("phone-canonic-uuid", True, is_phone=True)


def test_play_sound_tracker_still_uses_nova(monkeypatch):
    sent = []

    class _Receiver:
        def get_fcm_token(self):
            return "fcm-token"

    monkeypatch.setattr(sound_action, "FcmReceiver", _Receiver)
    monkeypatch.setattr(sound_action, "nova_request", lambda scope, payload: sent.append((scope, payload)))

    assert sound_action.play_sound("6b0f41b7-0000-2ef9-ac1c-089e082ea830", True) == {
        "ok": True, "should_start": True,
    }
    assert len(sent) == 1

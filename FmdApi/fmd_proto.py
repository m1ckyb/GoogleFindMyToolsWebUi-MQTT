#
#  GoogleFindMyTools - A set of tools to interact with the Google Find My API
#  Copyright © 2024 Leon Böttger. All rights reserved.
#
"""Hand-rolled protobuf wire format helpers for Google's FMD gRPC service.

Phones are not Spot devices: they live on the private
``google.internal.fmd.FmdApiService`` gRPC service and are addressed by a
64-bit Android ID. Google never published a .proto for it, and the Find Hub
app's generated message classes are R8-obfuscated, so there is nothing to
compile Python classes from. The handful of messages involved are simple
enough to encode directly:

    ListDevicesRequest { Metadata metadata = 1; }

    ExecuteActionRequest {
      DeviceIdentifier identifier = 1;
      Action action = 2;
      Metadata metadata = 3;
    }

    Action { oneof { MakeSound make_sound = 1; StopSound stop_sound = 5; } }

    Metadata {
      int32  type              = 1;  // 2 - the value Find Hub hardcodes
      string request_uuid      = 2;  // fresh per request
      string fmd_client_uuid   = 3;  // stable per process
      Token  gcm_registration  = 4;  // Token { string token = 1; }
      bool   unknown           = 6;  // true for ExecuteAction only
    }

Only the two non-destructive sound actions are modelled here, on purpose:
the real Action oneof has ~18 cases (locate, lock, wipe, factory reset, ...)
and guessing the wrong number must never be possible from this code.

Decoding is intentionally just as narrow: we only need to recover the
``DeviceIdentifier`` message that ListDevices returned for a phone, so it can
be echoed back verbatim. Google rejects a rebuilt identifier with a bare
INTERNAL error, so the exact bytes matter (see FmdApi/fmd_client.py).
"""

from __future__ import annotations

# Wire types from the protobuf encoding spec.
_WIRE_VARINT = 0
_WIRE_FIXED64 = 1
_WIRE_LENGTH_DELIMITED = 2
_WIRE_FIXED32 = 5

# Metadata field 1. Find Hub sets this to Lvmk.u(4), which unconditionally
# returns 2 regardless of its argument - it is not derived from the phone's
# device type.
FMD_METADATA_TYPE = 2


class ProtoError(ValueError):
    """Raised when bytes are not well-formed protobuf wire data."""


def encode_varint(value: int) -> bytes:
    """Encode a non-negative integer as a base-128 varint."""
    if value < 0:
        raise ValueError("varint value must be non-negative")
    out = bytearray()
    while True:
        bits = value & 0x7F
        value >>= 7
        if value:
            out.append(bits | 0x80)
        else:
            out.append(bits)
            return bytes(out)


def decode_varint(data: bytes, offset: int) -> tuple[int, int]:
    """Decode one varint, returning (value, new offset)."""
    value = 0
    shift = 0
    while True:
        if offset >= len(data):
            raise ProtoError("truncated varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
        if shift > 63:
            raise ProtoError("varint is too long")


def _tag(field_number: int, wire_type: int) -> bytes:
    if field_number <= 0:
        raise ValueError("field number must be positive")
    return encode_varint((field_number << 3) | wire_type)


def encode_varint_field(field_number: int, value: int) -> bytes:
    return _tag(field_number, _WIRE_VARINT) + encode_varint(value)


def encode_bool_field(field_number: int, value: bool) -> bytes:
    return encode_varint_field(field_number, 1 if value else 0)


def encode_bytes_field(field_number: int, value: bytes) -> bytes:
    return _tag(field_number, _WIRE_LENGTH_DELIMITED) + encode_varint(len(value)) + value


def encode_string_field(field_number: int, value: str) -> bytes:
    return encode_bytes_field(field_number, value.encode("utf-8"))


def encode_message_field(field_number: int, value: bytes) -> bytes:
    return encode_bytes_field(field_number, value)


def iter_fields(data: bytes):
    """Yield ``(field_number, wire_type, value)`` for every field in *data*.

    Varint fields yield an int, fixed-width fields yield their raw bytes and
    length-delimited fields yield their payload bytes. Groups (wire types 3
    and 4) are obsolete and not emitted by the FMD service, so they raise.
    """
    offset = 0
    while offset < len(data):
        key, offset = decode_varint(data, offset)
        field_number = key >> 3
        wire_type = key & 0x07
        if field_number <= 0:
            raise ProtoError(f"invalid field number {field_number}")

        if wire_type == _WIRE_VARINT:
            value, offset = decode_varint(data, offset)
        elif wire_type == _WIRE_LENGTH_DELIMITED:
            length, offset = decode_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ProtoError("truncated length-delimited field")
            value = data[offset:end]
            offset = end
        elif wire_type == _WIRE_FIXED64:
            end = offset + 8
            if end > len(data):
                raise ProtoError("truncated fixed64 field")
            value = data[offset:end]
            offset = end
        elif wire_type == _WIRE_FIXED32:
            end = offset + 4
            if end > len(data):
                raise ProtoError("truncated fixed32 field")
            value = data[offset:end]
            offset = end
        else:
            raise ProtoError(f"unsupported wire type {wire_type}")

        yield field_number, wire_type, value


def _is_android_id_message(data: bytes, android_id: int) -> bool:
    """True when *data* is an ``AndroidId { int64 android_id = 1; }``."""
    try:
        for field_number, wire_type, value in iter_fields(data):
            if field_number == 1 and wire_type == _WIRE_VARINT and value == android_id:
                return True
    except ProtoError:
        return False
    return False


class DeviceIdentifierNotFound(LookupError):
    """ListDevices returned no DeviceIdentifier for the requested phone."""


def find_device_identifier(payload: bytes, android_id: int) -> bytes:
    """Return the raw ``DeviceIdentifier`` bytes for *android_id*.

    Walks the response's nested messages looking for the AndroidId message
    and returns its immediate parent - the DeviceIdentifier that must be
    echoed verbatim in ExecuteAction. Returning the original bytes rather
    than rebuilding the message keeps fields we don't model (device type and
    any future subfields) intact.
    """
    found = _find_identifier(payload, int(android_id))
    if found is None:
        raise DeviceIdentifierNotFound(
            f"ListDevices response did not contain an identifier for Android ID {android_id}"
        )
    return found


def _find_identifier(message: bytes, android_id: int) -> bytes | None:
    try:
        fields = list(iter_fields(message))
    except ProtoError:
        return None

    # DeviceIdentifier has the AndroidId message as a direct child (field 1
    # for phones), so the message currently being inspected is the identifier
    # we need to echo back. Only the identifier oneof's field numbers count,
    # so an unrelated message that happens to contain an AndroidId-shaped
    # payload in some other field is not mistaken for one. Recurse only when
    # it isn't.
    for field_number, wire_type, value in fields:
        if (
            field_number in (1, 3, 5)
            and wire_type == _WIRE_LENGTH_DELIMITED
            and _is_android_id_message(value, android_id)
        ):
            return message

    for field_number, wire_type, value in fields:
        if wire_type != _WIRE_LENGTH_DELIMITED:
            continue
        found = _find_identifier(value, android_id)
        if found is not None:
            return found
    return None

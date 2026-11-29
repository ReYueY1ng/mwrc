from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from mwrc.protocol import (
    PROTOCOL_VERSION,
    Envelope,
    ErrorCode,
    ProtocolError,
    decode,
    encode,
    error_envelope,
)


def test_error_codes_are_the_closed_set() -> None:
    assert {code.value for code in ErrorCode} == {
        "PROTOCOL_MISMATCH",
        "BAD_MESSAGE",
        "BAD_TOKEN",
        "RAW_LOADER_MISSING",
        "CLIENT_DISCONNECTED",
    }


def test_round_trip_keeps_fields() -> None:
    frame = encode(Envelope(type="chat", id="7", data={"message": "hi"}))
    envelope = decode(frame)
    assert envelope.type == "chat"
    assert envelope.id == "7"
    assert envelope.data == {"message": "hi"}
    assert envelope.protocol == PROTOCOL_VERSION


def test_protocol_defaults_to_one() -> None:
    assert decode('{"type": "chat"}').protocol == 1


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"type": 5}',
        '{"data": {}}',
        '{"type": "chat", "extra": true}',
        '{"type": "  "}',
    ],
)
def test_malformed_frames_raise_protocol_error(payload: str) -> None:
    with pytest.raises(ProtocolError):
        decode(payload)


def test_bytes_frames_decode() -> None:
    assert decode(b'{"type": "print"}').type == "print"


def test_encode_omits_null_id() -> None:
    assert "id" not in json.loads(encode(Envelope(type="chat")))


def test_error_envelope_carries_the_code() -> None:
    envelope = error_envelope(ErrorCode.BAD_TOKEN, "token missing or invalid")
    assert envelope.type == "error"
    assert envelope.data == {"code": "BAD_TOKEN", "message": "token missing or invalid"}


def test_envelope_rejects_unknown_keys() -> None:
    with pytest.raises(ValidationError):
        Envelope.model_validate({"type": "chat", "nope": 1})

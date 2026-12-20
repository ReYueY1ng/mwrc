from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from mwrc.protocol import (
    PAYLOAD_HINT_THRESHOLD_BYTES,
    PROTOCOL_VERSION,
    Envelope,
    ErrorCode,
    ProtocolError,
    decode,
    encode,
    error_envelope,
    payload_hint,
    send_payload,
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


def test_payload_hint_only_precedes_large_frames() -> None:
    small = encode(Envelope(type="showmsg", data={"message": "hello"}))
    assert payload_hint(small) is None
    big = encode(Envelope(type="showmsg", data={"message": "x" * PAYLOAD_HINT_THRESHOLD_BYTES}))
    raw = payload_hint(big)
    assert raw is not None
    hint = decode(raw)
    assert hint.type == "payload_hint"
    assert hint.data == {"bytes": len(big.encode("utf-8"))}


async def test_send_payload_puts_the_hint_before_the_frame() -> None:
    class Sink:
        def __init__(self) -> None:
            self.frames: list[str] = []

        async def send(self, frame: str) -> None:
            self.frames.append(frame)

    sink = Sink()
    small = encode(Envelope(type="showmsg", data={"message": "hello"}))
    await send_payload(sink, small)
    assert sink.frames == [small]
    sink.frames.clear()
    big = encode(Envelope(type="showmsg", data={"message": "x" * PAYLOAD_HINT_THRESHOLD_BYTES}))
    await send_payload(sink, big)
    assert len(sink.frames) == 2
    assert decode(sink.frames[0]).type == "payload_hint"
    assert sink.frames[1] == big

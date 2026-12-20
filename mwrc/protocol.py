"""One WebSocket, JSON both ways, every frame an envelope.

The game client batches queued envelopes into a JSON array, so inbound framing
is "array of envelopes or one envelope".
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

PROTOCOL_VERSION = 1
PAYLOAD_HINT_THRESHOLD_BYTES = 8 * 1024


class ErrorCode(StrEnum):
    PROTOCOL_MISMATCH = "PROTOCOL_MISMATCH"
    BAD_MESSAGE = "BAD_MESSAGE"
    BAD_TOKEN = "BAD_TOKEN"
    RAW_LOADER_MISSING = "RAW_LOADER_MISSING"
    CLIENT_DISCONNECTED = "CLIENT_DISCONNECTED"


class ProtocolError(Exception):
    pass


class Envelope(BaseModel):
    # extra="forbid": a misspelled field is an error, never silently dropped.
    model_config = ConfigDict(extra="forbid")

    protocol: int = PROTOCOL_VERSION
    type: str
    id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _type_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("type must be a non-empty string")
        return value


def decode(raw: str | bytes) -> Envelope:
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON: {exc.msg} at column {exc.colno}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("message must be a JSON object")
    try:
        return Envelope.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first["loc"]) or "<root>"
        raise ProtocolError(f"invalid field {location}: {first['msg']}") from exc


def encode(envelope: Envelope | dict[str, Any]) -> str:
    env = envelope if isinstance(envelope, Envelope) else Envelope.model_validate(envelope)
    return json.dumps(env.model_dump(exclude_none=True), ensure_ascii=False)


def payload_hint(frame: str) -> str | None:
    size = len(frame.encode("utf-8"))
    if size < PAYLOAD_HINT_THRESHOLD_BYTES:
        return None
    return encode(Envelope(type="payload_hint", data={"bytes": size}))


async def send_payload(connection: Any, frame: str) -> None:
    hint = payload_hint(frame)
    if hint is not None:
        await connection.send(hint)
    await connection.send(frame)


def error_envelope(code: ErrorCode, message: str, id: str | None = None) -> Envelope:
    return Envelope(type="error", id=id, data={"code": code.value, "message": message})

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from loguru import logger
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

from mwrc.bus import running_loop
from mwrc.protocol import (
    PROTOCOL_VERSION,
    Envelope,
    ErrorCode,
    ProtocolError,
    decode,
    encode,
    error_envelope,
    send_payload,
)

if TYPE_CHECKING:
    from mwrc.context import AppContext

HANDSHAKE_TIMEOUT_SECONDS = 10.0
CLOSE_BAD_TOKEN = "bad token"
CLOSE_PROTOCOL_MISMATCH = "protocol mismatch"
CLOSE_SUPERSEDED = "superseded"
CLOSE_PROBE = "probe"
PROBE_KEY = "probe"
HEARTBEAT_INTERVAL_SECONDS = 15.0
HEARTBEAT_TIMEOUT_SECONDS = 5.0
BAD_TOKEN_MESSAGE = "token missing or invalid"
FLAT_CLIENT_TYPES = frozenset({"init", "chat", "print", "ListPlugins", "hello"})
ENVELOPE_KEYS = frozenset({"protocol", "type", "id", "data"})
ORIGIN_SCHEMES = frozenset({"http", "https"})


class ClientNotConnectedError(Exception):
    pass


class RequestTimeoutError(Exception):
    pass


class RequestCancelledError(Exception):
    """The client went away while a request was outstanding."""


def is_loopback_origin(origin: str) -> bool:
    """Whether an Origin header names a loopback host, by parsing it rather than prefix matching.

    The game's engine-level WebSocket (``LuaWebSocketMgr``) always sends
    ``Origin: http://127.0.0.1:<port>``, so a loopback origin is the real client. A browser
    page can only send its own origin, and no page served from elsewhere can claim a loopback
    host, so admitting loopback leaves the browser threat model intact. Parsing is what keeps
    ``http://127.0.0.1.evil.example`` out: its host is ``127.0.0.1.evil.example``, not loopback.
    """
    try:
        parts = urlsplit(origin)
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in ORIGIN_SCHEMES or host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def origin_gate(allowed: list[str]) -> Any:
    """Reject a non-loopback Origin that is not allow-listed; a missing Origin is accepted.

    ``allowed`` is consulted on every handshake, so ``context.config.allowed_origins``
    can be updated in place by ``/reload-config`` without restarting the server.
    """

    def process_request(connection: ServerConnection, request: Any) -> Response | None:
        origin = request.headers.get("Origin")
        if origin is None or origin in allowed or is_loopback_origin(origin):
            return None
        logger.warning(f"refused websocket handshake from Origin {origin!r}")
        return connection.respond(403, "forbidden origin\n")

    return process_request


class Gateway:
    def __init__(self, context: AppContext) -> None:
        self._context = context
        self._server: Server | None = None
        self._pending: dict[str, asyncio.Future[Envelope]] = {}
        self._request_lock: asyncio.Lock | None = None
        self._next_request = 0
        self._heartbeat: asyncio.Task[None] | None = None
        self.last_latency_ms: float | None = None

    @property
    def server(self) -> Server | None:
        return self._server

    @property
    def bound_port(self) -> int:
        if self._server is None:
            raise RuntimeError("server is not started")
        return int(self._server.sockets[0].getsockname()[1])

    async def start(self) -> Server:
        config = self._context.config
        config.validate_for_serve()
        self._context.host_loop = running_loop()
        self._context.bus.bind_loop(self._context.host_loop)
        self._server = await serve(
            self._handle,
            config.host,
            config.port,
            max_size=config.max_message_bytes,
            process_request=origin_gate(config.allowed_origins),
        )
        logger.info(f"websocket server listening on ws://{config.host}:{self.bound_port}")
        return self._server

    async def stop(self) -> None:
        connection = self._context.active_client
        self._context.active_client = None
        if connection is not None:
            await _quiet_close(connection, "server shutting down")
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            logger.info("websocket server stopped")

    async def send(self, envelope: Envelope | dict[str, Any]) -> None:
        connection = self._context.active_client
        if connection is None:
            raise ClientNotConnectedError("client is not connected")
        await send_payload(connection, encode(envelope))

    async def send_request(
        self, event_type: str, data: dict[str, Any], *, timeout_seconds: float = 5.0
    ) -> Envelope:
        """Send an envelope and wait for the client's reply carrying the same ``id``.

        The reply is whatever envelope the client sends back with this ``id``; it is
        still published on the bus like any other frame, so existing subscribers are
        unaffected. A disconnect or timeout fails the request instead of hanging a
        plugin forever.
        """
        if self._request_lock is None:
            self._request_lock = asyncio.Lock()
        async with self._request_lock:
            self._next_request += 1
            request_id = f"req-{self._next_request}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Envelope] = loop.create_future()
        self._pending[request_id] = future
        try:
            await self.send(Envelope(type=event_type, id=request_id, data=data))
            async with asyncio.timeout(timeout_seconds):
                return await future
        except TimeoutError as exc:
            raise RequestTimeoutError(
                f"no reply to {event_type} (id {request_id}) within {timeout_seconds}s"
            ) from exc
        finally:
            self._pending.pop(request_id, None)

    def _resolve_request(self, envelope: Envelope) -> bool:
        if envelope.id is None:
            return False
        future = self._pending.get(envelope.id)
        if future is None or future.done():
            return False
        future.set_result(envelope)
        return True

    def fail_pending_requests(self, reason: str) -> None:
        """Fail every outstanding request; a disconnect must not leave one hanging."""
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(RequestCancelledError(reason))
        self._pending.clear()

    async def _handle(self, connection: ServerConnection) -> None:
        peer = _peer(connection)
        try:
            outcome = await self._handshake(connection, peer)
        except ConnectionClosed:
            return
        if outcome == "probe":
            await _quiet_close(connection, CLOSE_PROBE)
            return
        if outcome != "ok":
            return
        previous = self._context.active_client
        self._context.active_client = connection
        if previous is not None and previous is not connection:
            logger.info(f"closing previous client from {_peer(previous)}: {CLOSE_SUPERSEDED}")
            await _quiet_close(previous, CLOSE_SUPERSEDED)
        logger.info(f"client {peer} connected")
        # Plugins used to poll client_connected(); a connected/disconnected event lets
        # them react once instead of sampling a boolean.
        self._context.bus.publish("client.connected", {"peer": peer})
        self._start_heartbeat(connection)
        try:
            await self._read_loop(connection)
        finally:
            self._stop_heartbeat()
            successor = self._context.active_client
            if successor is connection:
                self._context.active_client = None
                if self._context.client_plugins is not None:
                    self._context.client_plugins.reset()
            # A superseded connection's finally runs after its replacement took the
            # slot; announcing a disconnect there would contradict client_connected().
            # Any other teardown (close, server stop, error) did end the session.
            if successor in (None, connection):
                self.fail_pending_requests("client disconnected")
                self._context.bus.publish("client.disconnected", {"peer": peer})
            logger.info(f"client {peer} disconnected")

    def _start_heartbeat(self, connection: ServerConnection) -> None:
        self._stop_heartbeat()
        self._heartbeat = asyncio.create_task(
            self._heartbeat_loop(connection), name="mwrc-heartbeat"
        )

    def _stop_heartbeat(self) -> None:
        task = self._heartbeat
        self._heartbeat = None
        if task is not None and not task.done():
            task.cancel()
        self.last_latency_ms = None

    async def _heartbeat_loop(self, connection: ServerConnection) -> None:
        """Round-trip a tiny envelope so a stalled client is visible in /status."""
        while self._context.active_client is connection:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
            if self._context.active_client is not connection:
                return
            started = asyncio.get_running_loop().time()
            try:
                await self.send_request("ping", {}, timeout_seconds=HEARTBEAT_TIMEOUT_SECONDS)
            except (RequestTimeoutError, ClientNotConnectedError):
                logger.warning(
                    f"heartbeat to {_peer(connection)} got no answer within "
                    f"{HEARTBEAT_TIMEOUT_SECONDS}s"
                )
                continue
            except (RequestCancelledError, ConnectionClosed, asyncio.CancelledError):
                return
            self.last_latency_ms = (asyncio.get_running_loop().time() - started) * 1000.0

    async def _handshake(self, connection: ServerConnection, peer: str) -> str:
        """Return "ok", "probe" (authenticated doctor probe) or "reject"."""
        try:
            raw = await asyncio.wait_for(connection.recv(), HANDSHAKE_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning(f"client {peer} sent no hello within {HANDSHAKE_TIMEOUT_SECONDS}s")
            await _quiet_close(connection, CLOSE_BAD_TOKEN)
            return "reject"
        try:
            envelope = decode(_lift_flat_frame(raw))
        except ProtocolError as exc:
            await self._reject(connection, ErrorCode.BAD_TOKEN, BAD_TOKEN_MESSAGE, CLOSE_BAD_TOKEN)
            logger.warning(f"client {peer} sent an unreadable hello: {exc}")
            return "reject"
        if envelope.type != "hello":
            await self._reject(connection, ErrorCode.BAD_TOKEN, BAD_TOKEN_MESSAGE, CLOSE_BAD_TOKEN)
            logger.warning(f"client {peer} sent {envelope.type!r} before hello")
            return "reject"
        if envelope.protocol != PROTOCOL_VERSION:
            await self._reject(
                connection,
                ErrorCode.PROTOCOL_MISMATCH,
                _mismatch_text(envelope.protocol),
                CLOSE_PROTOCOL_MISMATCH,
            )
            logger.warning(f"client {peer}: {_mismatch_text(envelope.protocol)}")
            return "reject"
        if not self._token_ok(envelope):
            await self._reject(connection, ErrorCode.BAD_TOKEN, BAD_TOKEN_MESSAGE, CLOSE_BAD_TOKEN)
            logger.warning(f"client {peer} presented a bad token")
            return "reject"
        await connection.send(
            encode(Envelope(type="hello_ok", data={"protocol": PROTOCOL_VERSION}))
        )
        # A probe proves the token and the protocol without becoming the active
        # client: `mwrc doctor` runs while the game is connected and must not
        # close that connection with `superseded`.
        return "probe" if envelope.data.get(PROBE_KEY) is True else "ok"

    def _token_ok(self, envelope: Envelope) -> bool:
        expected = self._context.config.token
        if not expected:
            return True
        supplied = envelope.data.get("token")
        if not isinstance(supplied, str):
            return False
        # hmac.compare_digest refuses str inputs that are not pure ASCII, so a
        # user who puts a Chinese or emoji token in config.json would otherwise
        # crash the handshake with a TypeError instead of a clean refusal.
        return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

    async def _reject(
        self, connection: ServerConnection, code: ErrorCode, message: str, reason: str
    ) -> None:
        await connection.send(encode(error_envelope(code, message)))
        await _quiet_close(connection, reason)

    def _too_large(self, raw: str | bytes) -> tuple[int, int] | None:
        size = len(raw.encode("utf-8", "replace")) if isinstance(raw, str) else len(raw)
        limit = self._context.config.max_message_bytes
        return (size, limit) if size > limit else None

    async def _read_loop(self, connection: ServerConnection) -> None:
        try:
            async for raw in connection:
                oversized = self._too_large(raw)
                if oversized is not None:
                    # The websockets layer drops an oversized frame before ``_read_loop``
                    # sees it; this path exists for a transport that hands one over, so a
                    # client gets a reason instead of a silent close.
                    size, limit = oversized
                    logger.warning(f"refused a {size}-byte frame (max {limit})")
                    await connection.send(
                        encode(
                            error_envelope(
                                ErrorCode.BAD_MESSAGE,
                                f"frame is {size} bytes; the limit is {limit}",
                            )
                        )
                    )
                    continue
                if not await self._consume(connection, raw):
                    return
        except ConnectionClosed:
            return

    async def _consume(self, connection: ServerConnection, raw: str | bytes) -> bool:
        for parsed in _parse_frames(raw):
            try:
                envelope = _decode_parsed(parsed)
            except ProtocolError as exc:
                logger.warning(f"bad message: {exc}")
                await connection.send(encode(error_envelope(ErrorCode.BAD_MESSAGE, str(exc))))
                continue
            if envelope.protocol != PROTOCOL_VERSION:
                await self._reject(
                    connection,
                    ErrorCode.PROTOCOL_MISMATCH,
                    _mismatch_text(envelope.protocol),
                    CLOSE_PROTOCOL_MISMATCH,
                )
                return False
            self._context.bus.publish(envelope.type, envelope.data)
            self._resolve_request(envelope)
        return True


def _mismatch_text(sent: int) -> str:
    return f"protocol {PROTOCOL_VERSION} required; client sent {sent}"


def _lift_parsed(parsed: Any) -> Any:
    """Wrap one already-parsed flat frame, returning the dict decode() should see."""
    if not isinstance(parsed, dict) or "data" in parsed:
        return parsed
    if parsed.get("type") not in FLAT_CLIENT_TYPES:
        return parsed
    envelope: dict[str, Any] = {
        "type": parsed["type"],
        "data": {key: value for key, value in parsed.items() if key not in ENVELOPE_KEYS},
    }
    if parsed.get("protocol") is not None:
        envelope["protocol"] = parsed["protocol"]
    if parsed.get("id") is not None:
        envelope["id"] = parsed["id"]
    return envelope


def _lift_flat_frame(payload: str) -> str:
    """Wrap the pre-envelope shape the bundled client queues into ``data``.

    Only the four client-to-server message types are lifted, and only when the
    frame has no ``data`` key, so an envelope carrying anything else is still
    validated strictly (unknown keys stay a BAD_MESSAGE).
    """
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError:
        return payload
    lifted = _lift_parsed(parsed)
    return payload if lifted is parsed else json.dumps(lifted)


def _decode_parsed(parsed: Any) -> Envelope:
    """Validate one already-parsed frame without a round trip through JSON text."""
    from pydantic import ValidationError

    lifted = _lift_parsed(parsed)
    if not isinstance(lifted, dict):
        raise ProtocolError("message must be a JSON object")
    try:
        return Envelope.model_validate(lifted)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first["loc"]) or "<root>"
        raise ProtocolError(f"invalid field {location}: {first['msg']}") from exc


def _parse_frames(raw: str | bytes) -> list[Any]:
    """Split one wire frame into parsed JSON values, parsing once.

    A batch is a JSON array whose members may be objects or JSON-in-string; a single
    frame is one value. Returning parsed values keeps the per-frame path from
    loading the same bytes again in ``json.loads``/``json.dumps``.
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return [text]
    if not isinstance(parsed, list):
        return [parsed]
    return [_parse_member(item) for item in parsed]


def _parse_member(item: Any) -> Any:
    if not isinstance(item, str):
        return item
    try:
        return json.loads(item)
    except json.JSONDecodeError:
        return item


async def _quiet_close(connection: ServerConnection, reason: str) -> None:
    try:
        await connection.close(code=1000, reason=reason)
    except Exception:
        logger.debug(f"could not close connection cleanly ({reason})")


def _peer(connection: ServerConnection) -> str:
    address = connection.remote_address
    if not address:
        return "<unknown>"
    return f"{address[0]}:{address[1]}"

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mwrc.commands.base import BaseCommand
from mwrc.protocol import Envelope, encode, send_payload
from mwrc.server import RequestCancelledError, RequestTimeoutError

if TYPE_CHECKING:
    from mwrc.context import AppContext

DEFAULT_DEPTH = 4
MIN_DEPTH = 1
MAX_DEPTH = 16
DUMP_TIMEOUT_SECONDS = 10.0


class DumpCommand(BaseCommand):
    command = "dump"
    usage = "/dump <lua-expr> [--file <path>] [--depth N]"
    description = "evaluate a Lua expression on the client and print or save the dump"

    def __init__(self) -> None:
        self._results_attached = False

    async def handle(self, text: str, context: AppContext) -> None:
        try:
            expression, target, depth = parse_dump_args(text)
        except ValueError as exc:
            logger.warning(f"usage: {self.usage} ({exc})")
            return
        connection = context.active_client
        if connection is None:
            logger.error("client is not connected")
            return
        if target is None:
            await send_payload(
                connection,
                encode(
                    Envelope(
                        type="loadstring",
                        data={"message": _dump_expression(expression, depth), "noprint": True},
                    )
                ),
            )
            return
        gateway = context.state.get("gateway")
        if gateway is None:
            logger.error("dump --file needs the gateway the CLI builds at startup")
            return
        try:
            reply = await gateway.send_request(
                "dump_to_file",
                {"expr": expression, "path": target, "max_depth": depth},
                timeout_seconds=DUMP_TIMEOUT_SECONDS,
            )
        except (RequestTimeoutError, RequestCancelledError) as exc:
            logger.error(f"dump: {exc}")
            return
        self._report(reply.data)

    def _report(self, data: dict[str, object]) -> None:
        path = data.get("path", "?")
        if data.get("ok"):
            logger.info(f"dump: wrote {data.get('bytes', 0)} bytes to {path}")
        else:
            logger.error(f"dump: client could not write {path}: {data.get('err', 'unknown error')}")

    def _on_result(self, data: dict[str, object]) -> None:
        path = data.get("path", "?")
        if data.get("ok"):
            logger.info(f"dump: wrote {data.get('bytes', 0)} bytes to {path}")
        else:
            logger.error(f"dump: client could not write {path}: {data.get('err', 'unknown error')}")


def parse_dump_args(text: str) -> tuple[str, str | None, int]:
    tokens = text.split()
    expression: list[str] = []
    target: str | None = None
    depth = DEFAULT_DEPTH
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--file":
            if index + 1 >= len(tokens):
                raise ValueError("--file needs a path")
            target = tokens[index + 1]
            index += 2
            continue
        if token == "--depth":
            if index + 1 >= len(tokens):
                raise ValueError("--depth needs a number")
            depth = clamp_depth(tokens[index + 1])
            index += 2
            continue
        expression.append(token)
        index += 1
    if not expression:
        raise ValueError("missing lua expression")
    return " ".join(expression), target, depth


def clamp_depth(raw: str | int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"--depth must be an integer, got {raw!r}") from exc
    return max(MIN_DEPTH, min(MAX_DEPTH, value))


def _dump_expression(expression: str, depth: int) -> str:
    """A chunk that evaluates the expression and hands the *value* to the dump sink.

    The chunk must not return the dump text: the client's loadstring handler wraps
    a returned value in a result table and dumps that, which printed the dump as
    one nested quoted string. Calling ``MWRCClient.send_dump`` instead lets the
    client dump the value itself, chunking a long result exactly like `print`.
    """
    return (
        "local ok, v = pcall(function() return " + expression + " end)\n"
        "if not ok then\n"
        '  MWRCWebSocket:sendPrintWithTag("dump", "dump error: " .. tostring(v), "error")\n'
        "  return\n"
        "end\n"
        f"return MWRCClient.send_dump(v, {{ max_depth = {depth} }})"
    )

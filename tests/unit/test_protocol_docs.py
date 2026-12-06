"""Keep docs/PROTOCOL.md, docs/messages.schema.json and mwrc/protocol.py in lockstep.

mwrc/protocol.py is the normative validator; the schema and the prose are its
machine-readable and human-readable twins. Every assertion here reads the
committed documents (no fixtures), so an edit to only one side turns red.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import mwrc.api as api
from mwrc.protocol import PROTOCOL_VERSION, Envelope, ErrorCode, decode, encode

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_DOC = ROOT / "docs" / "PROTOCOL.md"
PLUGIN_DOC = ROOT / "docs" / "PLUGIN_API.md"
PLUGIN_DOC_ZH = ROOT / "docs" / "PLUGIN_DEV_ZH.md"
SCHEMA_FILE = ROOT / "docs" / "messages.schema.json"

JSON_FENCE = re.compile(r"^```json\n(.*?)^```", re.MULTILINE | re.DOTALL)
TABLE_ROW = re.compile(r"^\|(.+)\|\s*$")
BACKTICKED = re.compile(r"`([^`]+)`")
MODULE_REFERENCE = re.compile(r"`mwrc\.[a-z_.]+")


def schema() -> dict[str, Any]:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def sections() -> list[tuple[str, str]]:
    parts = PROTOCOL_DOC.read_text(encoding="utf-8").split("\n## ")
    return [(part.split("\n", 1)[0].strip(), part.partition("\n")[2]) for part in parts[1:]]


def is_flat_frame(block: Any) -> bool:
    return isinstance(block, dict) and "data" not in block and isinstance(block.get("type"), str)


def flat_frame_section() -> tuple[str, str]:
    for heading, body in sections():
        blocks = [json.loads(block) for block in JSON_FENCE.findall(body)]
        if any(is_flat_frame(block) for block in blocks):
            return heading, body
    raise AssertionError("docs/PROTOCOL.md no longer documents the flat client frame")


def documented_json_blocks() -> list[Any]:
    flat_heading, _ = flat_frame_section()
    body = "\n".join(body for heading, body in sections() if heading != flat_heading)
    return [json.loads(block) for block in JSON_FENCE.findall(body)]


def documented_envelopes() -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in documented_json_blocks():
        if isinstance(block, list):
            frames.extend(block)
        else:
            frames.append(block)
    assert frames, "docs/PROTOCOL.md documents no JSON example at all"
    return frames


def section(heading: str, document: Path = PROTOCOL_DOC) -> str:
    text = document.read_text(encoding="utf-8")
    wanted = f"## {heading}"
    start = text.index(wanted)
    rest = text[start + len(wanted) :]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def table_rows(heading: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section(heading).splitlines():
        match = TABLE_ROW.match(line.strip())
        if match is None:
            continue
        cells = [cell.strip() for cell in match.group(1).split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows[1:]


def branch_consts(document: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for branch in document["oneOf"]:
        type_schema = branch["allOf"][1]["properties"]["type"]
        values.append(type_schema["const"])
    return values


def resolve(node: Any, root: dict[str, Any]) -> Any:
    while isinstance(node, dict) and "$ref" in node:
        target: Any = root
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def is_type(value: Any, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    raise AssertionError(f"unhandled JSON Schema type {name!r}")


def matches(instance: Any, node: Any, root: dict[str, Any]) -> bool:
    node = resolve(node, root)
    if not isinstance(node, dict):
        return True
    if "const" in node and instance != node["const"]:
        return False
    if "enum" in node and instance not in node["enum"]:
        return False
    if "type" in node:
        names = node["type"] if isinstance(node["type"], list) else [node["type"]]
        if not any(is_type(instance, name) for name in names):
            return False
    if isinstance(instance, str):
        if len(instance) < node.get("minLength", 0):
            return False
        pattern = node.get("pattern")
        if pattern is not None and re.search(pattern, instance) is None:
            return False
    if is_type(instance, "number") and "minimum" in node and instance < node["minimum"]:
        return False
    if isinstance(instance, dict):
        if any(key not in instance for key in node.get("required", [])):
            return False
        properties = node.get("properties", {})
        extra = node.get("additionalProperties", True)
        for key, value in instance.items():
            known = key in properties
            if known and not matches(value, properties[key], root):
                return False
            if not known and extra is False:
                return False
            if not known and isinstance(extra, dict) and not matches(value, extra, root):
                return False
    items = node.get("items")
    if isinstance(instance, list) and isinstance(items, dict):
        return all(matches(item, items, root) for item in instance)
    return all(matches(instance, sub, root) for sub in node.get("allOf", [])) and _one_of(
        instance, node, root
    )


def _one_of(instance: Any, node: dict[str, Any], root: dict[str, Any]) -> bool:
    if "oneOf" not in node:
        return True
    return sum(1 for sub in node["oneOf"] if matches(instance, sub, root)) == 1


def test_schema_file_parses_and_is_draft_2020_12() -> None:
    document = schema()
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert isinstance(document["oneOf"], list) and document["oneOf"]


def test_documented_error_table_is_the_closed_enum() -> None:
    documented = {
        match.group(1)
        for row in table_rows("错误码")
        for match in [BACKTICKED.search(row[0])]
        if match is not None
    }
    assert documented == {code.value for code in ErrorCode}


def test_every_documented_example_round_trips_through_the_envelope() -> None:
    for frame in documented_envelopes():
        envelope = Envelope.model_validate(frame)
        again = decode(encode(envelope))
        assert (again.protocol, again.type, again.id, again.data) == (
            envelope.protocol,
            envelope.type,
            envelope.id,
            envelope.data,
        ), frame


def test_every_documented_example_matches_exactly_one_schema_branch() -> None:
    document = schema()
    for frame in documented_envelopes():
        assert matches(frame, document, document), f"{frame} matches no oneOf branch"


def test_envelope_field_set_equals_the_model() -> None:
    envelope_schema = schema()["$defs"]["envelope"]
    model_fields = Envelope.model_fields
    assert set(envelope_schema["properties"]) == set(model_fields)
    assert set(envelope_schema["required"]) == {
        name for name, field in model_fields.items() if field.is_required()
    }
    assert envelope_schema["additionalProperties"] is False
    assert model_fields["protocol"].default == PROTOCOL_VERSION


def test_every_branch_only_pins_the_type_and_targets_the_shared_envelope() -> None:
    document = schema()
    envelope = document["$defs"]["envelope"]
    assert set(envelope["required"]) == {"type"}
    for branch in document["oneOf"]:
        assert branch["allOf"][0] == {"$ref": "#/$defs/envelope"}
        payload_layer = branch["allOf"][1]
        assert set(payload_layer["properties"]) == {"type", "data"}
        assert "required" not in payload_layer, (
            "data has a default in the model, so it cannot be required"
        )


def test_the_schema_does_not_require_any_field_the_model_defaults() -> None:
    envelope_schema = schema()["$defs"]["envelope"]
    defaulted = {name for name, field in Envelope.model_fields.items() if not field.is_required()}
    assert defaulted == {"protocol", "id", "data"}
    assert set(envelope_schema["required"]) & defaulted == set()


def test_a_frame_without_data_is_valid_on_both_sides() -> None:
    document = schema()
    for frame in ({"type": "chat"}, {"type": "ListPlugins"}):
        assert Envelope.model_validate(frame).data == {}
        assert matches(frame, document, document)


def test_documented_message_table_equals_the_schema_branches() -> None:
    listed = {row[1].strip("`") for row in table_rows("消息一览")}
    consts = branch_consts(schema())
    assert listed == set(consts)
    assert len(consts) == len(set(consts)), "a oneOf branch is duplicated"


def test_every_schema_branch_has_a_worked_example() -> None:
    example_types = {frame["type"] for frame in documented_envelopes()}
    assert example_types == set(branch_consts(schema()))


def test_documented_bad_message_text_is_what_the_model_produces() -> None:
    from mwrc.protocol import ProtocolError

    with pytest.raises(ProtocolError) as raised:
        decode(json.dumps({"type": 5}))
    documented = {
        block["data"]["message"]
        for block in documented_envelopes()
        if block.get("type") == "error" and block["data"]["code"] == "BAD_MESSAGE"
    }
    assert str(raised.value) in documented


def test_the_flat_frame_example_is_not_a_valid_envelope() -> None:
    _, body = flat_frame_section()
    blocks = [json.loads(block) for block in JSON_FENCE.findall(body)]
    flat = next(block for block in blocks if is_flat_frame(block))
    with pytest.raises(ValidationError):
        Envelope.model_validate(flat)
    assert not matches(flat, schema(), schema())


def test_protocol_version_is_one_everywhere() -> None:
    assert PROTOCOL_VERSION == 1
    document = schema()
    assert document["$defs"]["envelope"]["properties"]["protocol"]["default"] == 1
    hello_ok = next(
        branch
        for branch in document["oneOf"]
        if branch["allOf"][1]["properties"]["type"]["const"] == "hello_ok"
    )
    assert hello_ok["allOf"][1]["properties"]["data"]["properties"]["protocol"]["const"] == 1
    assert "PROTOCOL_VERSION" in PROTOCOL_DOC.read_text(encoding="utf-8")


def test_documented_close_reasons_match_the_server_constants() -> None:
    from mwrc.server import (
        CLOSE_BAD_TOKEN,
        CLOSE_PROBE,
        CLOSE_PROTOCOL_MISMATCH,
        CLOSE_SUPERSEDED,
        HANDSHAKE_TIMEOUT_SECONDS,
    )

    reasons = {
        match.group(1)
        for row in table_rows("关闭原因")
        for match in [BACKTICKED.search(row[0])]
        if match is not None
    }
    assert reasons == {
        CLOSE_BAD_TOKEN,
        CLOSE_PROTOCOL_MISMATCH,
        CLOSE_SUPERSEDED,
        CLOSE_PROBE,
        "server shutting down",
    }
    text = PROTOCOL_DOC.read_text(encoding="utf-8")
    assert f"**{HANDSHAKE_TIMEOUT_SECONDS:g} 秒**" in text


def test_plugin_doc_documents_exactly_the_public_facade() -> None:
    text = PLUGIN_DOC.read_text(encoding="utf-8")
    fences = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    facade = next(fence for fence in fences if "suppress_hot_reload" in fence)
    documented = set(re.findall(r"^\s{4}([A-Za-z_][A-Za-z_0-9]*),$", facade, re.MULTILINE))
    assert documented == set(api.__all__)
    assert [name for name in documented if name.startswith("_")] == []
    for name in ("subs", "entry", "pluginstate.json"):
        assert name in text, name


def test_plugin_doc_only_names_api_and_the_two_forbidden_modules() -> None:
    text = PLUGIN_DOC.read_text(encoding="utf-8")
    modules = {match.group(0).strip("`") for match in MODULE_REFERENCE.finditer(text)}
    unexplained = {
        name
        for name in modules
        if not re.fullmatch(r"mwrc\.api(\.[a-z_]+)?", name)
        and name not in {"mwrc.server", "mwrc.hotreload"}
    }
    assert unexplained == set()


def test_plugin_doc_quotes_the_loader_log_template() -> None:
    """The docs must publish the template; the runtime format is pinned behaviourally.

    ``tests/unit/test_pluginmgr.py::test_load_and_unload_log_lines`` captures the real
    loguru records, so a behaviour-preserving edit to ``pluginmgr.py`` cannot turn this red.
    """
    text = PLUGIN_DOC.read_text(encoding="utf-8")
    assert "loaded plugin <name> (entry=<file>, subs=<N>)" in text


def test_no_documented_example_carries_a_private_or_unknown_envelope_key() -> None:
    allowed = set(Envelope.model_fields)
    for frame in documented_envelopes():
        assert set(frame) <= allowed, frame


@pytest.mark.parametrize(
    "frame",
    [
        {"protocol": 1, "type": "chat", "data": {"message": "x"}, "surprise": 1},
        {"type": "  ", "data": {}},
    ],
)
def test_the_schema_is_not_looser_than_the_model(frame: dict[str, Any]) -> None:
    document = schema()
    with pytest.raises(ValidationError):
        Envelope.model_validate(frame)
    assert not matches(frame, document, document)


def test_the_chinese_guide_documents_exactly_the_public_facade() -> None:
    """The Chinese guide is the entry point for plugin authors; it must not drift.

    A reader who learns the API from PLUGIN_DEV_ZH.md and finds a name missing there
    will reach for an internal module instead, which is the failure this guards.
    """
    text = PLUGIN_DOC_ZH.read_text(encoding="utf-8")
    fences = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    facade = next(fence for fence in fences if "suppress_hot_reload" in fence)
    documented = set(re.findall(r"^\s{4}([A-Za-z_][A-Za-z_0-9]*),$", facade, re.MULTILINE))
    assert documented == set(api.__all__)


def test_list_plugins_uplink_example_is_an_envelope_not_a_flat_frame() -> None:
    frames = [
        frame
        for frame in documented_envelopes()
        if frame.get("type") == "ListPlugins" and frame.get("data")
    ]
    assert frames, "the protocol doc must show an uplink ListPlugins example"
    for frame in frames:
        assert "data" in frame, f"{frame} still uses the flat shape"
        assert "plugins" in frame["data"], f"{frame} has no data.plugins"
    assert {"plugins"} == set(frames[0]["data"])


def test_event_schema_matches_the_handlers_and_the_protocol_table() -> None:
    from mwrc.events import BUILTIN_EVENTS, EVENT_FIELDS, EVENT_KINDS

    assert tuple(cls.event for cls in BUILTIN_EVENTS) == EVENT_KINDS
    assert set(EVENT_FIELDS) == set(EVENT_KINDS)
    documented = {row[1].strip("`") for row in table_rows("消息一览") if row[0] == "上行"}
    assert set(EVENT_KINDS) <= documented, (
        f"events missing from the uplink table: {sorted(set(EVENT_KINDS) - documented)}"
    )
    for kind, field in EVENT_FIELDS.items():
        assert field.get("type") == "object"
        assert isinstance(field.get("description"), str) and field["description"], kind

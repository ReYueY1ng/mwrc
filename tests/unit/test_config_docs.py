"""Keep AppConfig, config.example.json and docs/CONFIG.md on the same key set.

A field added to the model without a matching row in both shipped templates is a
documentation bug the rest of the suite cannot see: the code works, and a reader
of CONFIG.md never learns the key exists. Each source is parsed independently
here, and the three sets are compared, so any one-sided edit turns this red.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from mwrc.config import AppConfig

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_FILE = ROOT / "config.example.json"
CONFIG_DOC = ROOT / "docs" / "CONFIG.md"
TABLE_ROW = re.compile(r"^\|(.+)\|\s*$")
CONFIG_TABLE_HEADER = ("键", "类型", "默认值", "说明")


def example_keys() -> set[str]:
    payload = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), "config.example.json must hold a JSON object"
    return set(payload)


def config_doc_keys() -> list[str]:
    """Every key listed in the config-key table of docs/CONFIG.md, in order.

    The document has a second table (environment variables) with a different
    header, so the header is what selects the right one instead of position.
    """
    keys: list[str] = []
    in_table = False
    for line in CONFIG_DOC.read_text(encoding="utf-8").splitlines():
        match = TABLE_ROW.match(line.strip())
        if match is None:
            in_table = False
            continue
        cells = [cell.strip() for cell in match.group(1).split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if not in_table:
            in_table = tuple(cells) == CONFIG_TABLE_HEADER
            continue
        keys.append(cells[0].strip("`"))
    assert keys, f"no config-key table with header {CONFIG_TABLE_HEADER} in {CONFIG_DOC.name}"
    return keys


def test_config_doc_table_has_no_duplicate_keys() -> None:
    keys = config_doc_keys()
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, f"{CONFIG_DOC.name} lists these keys twice: {duplicates}"


def test_model_fields_match_example_json() -> None:
    fields = set(AppConfig.model_fields)
    example = example_keys()
    assert fields - example == set(), (
        f"in AppConfig but missing from {EXAMPLE_FILE.name}: {sorted(fields - example)}"
    )
    assert example - fields == set(), (
        f"in {EXAMPLE_FILE.name} but not in AppConfig: {sorted(example - fields)}"
    )


def test_model_fields_match_config_doc_rows() -> None:
    fields = set(AppConfig.model_fields)
    documented = set(config_doc_keys())
    assert fields - documented == set(), (
        f"in AppConfig but undocumented in {CONFIG_DOC.name}: {sorted(fields - documented)}"
    )
    assert documented - fields == set(), (
        f"documented in {CONFIG_DOC.name} but absent from AppConfig: {sorted(documented - fields)}"
    )

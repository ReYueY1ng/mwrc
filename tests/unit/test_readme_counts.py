"""Keep the test count printed in README.md equal to what pytest really collects.

The count comes from a `pytest --collect-only -q` subprocess run against this
checkout rather than from the running session, so the guard is not
self-referential: it sees the same total a reader gets from `uv run pytest`,
this test included, and does not shift when the guard is added.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"

PYTHON_COUNT = re.compile(r"当前共 (\d+) 个 Python 测试。")

COLLECTED_ID = re.compile(r"^.+\.py::.+$")
COLLECTED_SUMMARY = re.compile(r"^(\d+) tests? collected", re.MULTILINE)


def readme_number(pattern: re.Pattern[str], what: str) -> tuple[int, int]:
    """The count README states for `what` and the line it sits on."""
    text = README.read_text(encoding="utf-8")
    matches = list(pattern.finditer(text))
    if not matches:
        raise AssertionError(
            f"README.md has no sentence stating the {what} count "
            f"(expected a line matching {pattern.pattern!r}); restore it so the count stays checked"
        )
    if len(matches) > 1:
        lines = [text.count("\n", 0, match.start()) + 1 for match in matches]
        raise AssertionError(f"README.md states the {what} count more than once, on lines {lines}")
    match = matches[0]
    return int(match.group(1)), text.count("\n", 0, match.start()) + 1


def collected_test_ids() -> list[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, (
        f"pytest --collect-only failed (exit {result.returncode}):\n{output}"
    )

    ids = [line for line in result.stdout.splitlines() if COLLECTED_ID.match(line)]
    summary = COLLECTED_SUMMARY.search(result.stdout)
    assert summary is not None, f"pytest --collect-only printed no summary line:\n{output}"
    assert int(summary.group(1)) == len(ids), (
        f"pytest summary says {summary.group(1)} tests but {len(ids)} ids parsed:\n{output}"
    )
    return ids


def test_readme_python_test_count_matches_pytest() -> None:
    written, line = readme_number(PYTHON_COUNT, "Python test")
    actual = len(collected_test_ids())
    assert written == actual, (
        f"README says {written} tests but pytest collects {actual}; update README.md:{line}"
    )

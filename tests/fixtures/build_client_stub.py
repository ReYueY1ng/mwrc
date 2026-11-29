"""Minimal stand-in for the plugins repo's ``tools/build_client.py``.

The real build script lives in the miniworld-mcp plugin and the core repo must
not reach into it, so the hot-reload tests copy this file into a temporary
plugin folder instead. It keeps the contract ``mwrc.hotreload`` relies on:
bundle ``<folder>/src/lua/**/*.lua`` in sorted order into ``<folder>/client.lua``,
refuse to write a bundle ``luac5.1`` rejects, and replace the target atomically.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
PART_DIR = HERE / "src" / "lua"
TARGET = HERE / "client.lua"


def main() -> int:
    parts = sorted(PART_DIR.glob("**/*.lua"))
    body = "-- built\n" + "".join(
        f"do\n{part.read_text(encoding='utf-8')}\nend\n" for part in parts
    )

    luac = shutil.which("luac5.1")
    if luac:
        with tempfile.TemporaryDirectory(prefix="stub-luac-") as tmp:
            candidate = Path(tmp) / "bundle.lua"
            candidate.write_text(body, encoding="utf-8")
            check = subprocess.run([luac, "-p", str(candidate)], capture_output=True, text=True)
            if check.returncode != 0:
                print(f"Build failed: {check.stderr.strip()}", file=sys.stderr)
                return 1

    tmp_target = TARGET.with_suffix(".tmp")
    tmp_target.write_text(body, encoding="utf-8")
    os.replace(tmp_target, TARGET)
    print(f"bundled {len(parts)} parts")
    return 0


if __name__ == "__main__":
    sys.exit(main())

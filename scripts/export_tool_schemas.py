#!/usr/bin/env python3
"""Write the native MCP tools (name, description, input schema) for the app faces build.

The backend's ``scripts/build_app_catalog.py`` merges this file with the catalog tools,
each app's Tool access approvals and the trigger catalog.

Usage:
    ./.venv/bin/python scripts/export_tool_schemas.py
    ./.venv/bin/python scripts/export_tool_schemas.py --check
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools import load_tool_classes  # noqa: E402

OUTPUT = _ROOT.parent / "integrations" / "catalog" / "native_tools.json"


def build() -> str:
    tools = []
    for cls in sorted(load_tool_classes(), key=lambda c: c.name):
        try:
            schema = cls.input_schema()
        except Exception:
            schema = {"type": "object", "properties": {}}
        tools.append(
            {
                "name": cls.name,
                "description": " ".join(str(cls.description or "").split()),
                "version": str(getattr(cls, "version", "1.0.0")),
                "input_schema": schema,
            }
        )
    return json.dumps({"tools": tools}, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Fail if the file is stale.")
    args = parser.parse_args()
    content = build()
    if args.check:
        existing = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if existing != content:
            print("native_tools.json is stale. Run scripts/export_tool_schemas.py", file=sys.stderr)
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"Wrote {OUTPUT} ({len(content)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

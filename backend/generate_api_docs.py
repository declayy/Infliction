from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
PROJECT = BACKEND.parent
sys.path.insert(0, str(BACKEND))


def render_openapi() -> str:
    from server import app

    return json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Infliction's FastAPI OpenAPI schema.")
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT / "docs" / "api" / "openapi.json",
        help="Output JSON path (default: docs/api/openapi.json).",
    )
    parser.add_argument("--check", action="store_true", help="Fail if the existing export is stale.")
    args = parser.parse_args()
    expected = render_openapi()
    output = args.output.resolve()

    if args.check:
        try:
            actual = output.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"OpenAPI export missing or unreadable: {output}: {exc}", file=sys.stderr)
            return 1
        if actual != expected:
            print(f"OpenAPI export is stale: {output}", file=sys.stderr)
            return 1
        print(f"OpenAPI export current: {output}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    try:
        temporary.write_text(expected, encoding="utf-8", newline="\n")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"OpenAPI export written: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

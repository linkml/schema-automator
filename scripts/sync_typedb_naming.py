#!/usr/bin/env python
"""Sync the vendored copy of ``linkml.generators.typedb.naming``; ``--check`` fails if it is stale."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDORED = ROOT / "schema_automator" / "importers" / "typedb" / "naming.py"

MARKER = "# >>> BEGIN VENDORED CONTENT >>>"

HEADER = f"""# ---------------------------------------------------------------------------
# VENDORED FILE - DO NOT EDIT BY HAND
#
# Verbatim copy of linkml.generators.typedb.naming, not yet in a linkml release.
# Update with `make sync-typedb-naming`; import it directly once released.
# ---------------------------------------------------------------------------
{MARKER}
"""


def upstream_source() -> str:
    """Return the source of linkml's naming module; exits if linkml is not importable."""
    try:
        from linkml.generators.typedb import naming
    except ImportError:
        sys.exit(
            "linkml is not importable, so there is nothing to sync against.\n"
            "Install it (a linkml that ships linkml.generators.typedb) and retry."
        )
    return Path(naming.__file__).read_text()


def vendored_body() -> str:
    """Return the vendored copy's content below the marker, or '' if absent."""
    if not VENDORED.exists():
        return ""
    text = VENDORED.read_text()
    if MARKER not in text:
        return text
    return text.split(MARKER + "\n", 1)[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the copy is stale")
    args = parser.parse_args()

    upstream = upstream_source()
    current = vendored_body()

    if VENDORED.exists() and VENDORED.read_text() == HEADER + upstream:
        print(f"up to date: {VENDORED.relative_to(ROOT)}")
        return 0

    if args.check:
        print(
            f"STALE: {VENDORED.relative_to(ROOT)} differs from "
            "linkml.generators.typedb.naming.\nRun: make sync-typedb-naming",
            file=sys.stderr,
        )
        return 1

    VENDORED.write_text(HEADER + upstream)
    verb = "created" if not current else "updated"
    print(f"{verb}: {VENDORED.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

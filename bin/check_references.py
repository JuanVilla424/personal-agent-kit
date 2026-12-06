#!/usr/bin/env python3
"""check_references.py — integrity gate: every repo file the guides point to must exist.

A refactor can move or remove a file while the guides the agents read still name it, and nothing
notices: the agent follows a path that leads nowhere. This gate runs as an always-run pre-commit
hook and fails the commit while any reference is dangling.

Sources checked:
  - SOURCES       the root guides and the orientation persona (path tokens in the text)
  - JSON_SOURCES  bin/opencode/opencode.base.json (instructions and local MCP commands)

A token counts as a repo reference only when its FIRST segment is an existing top-level entry of
the repo (protocols/, bin/, configs/...). Words that do not map to the tree are ignored, and so are
placeholders ({...}), globs (*), URLs, ~/... and absolute paths, and so are the files of a
submodule (another repository, empty until it is checked out). A missing optional source is
skipped; a missing required one is a problem of its own.

Usage: python3 bin/check_references.py [--root REPO_ROOT] [--quiet]
"""

import argparse
import json
import re
import sys
from pathlib import Path

REQUIRED_SOURCES = ["AGENTS.md"]
OPTIONAL_SOURCES = [
    "README.md",
    "INSTALL.md",
    "DEVELOPMENT.md",
    "ARCHITECTURE.md",
    ".bmad/local/orientation.txt",
]
SOURCES = REQUIRED_SOURCES + OPTIONAL_SOURCES
JSON_SOURCES = ["bin/opencode/opencode.base.json"]

# a path with at least one directory and a final extension: dir/dir/name.ext
TOKEN = re.compile(r"(?<![\w/.@-])((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]+)")
SKIP_PREFIX = ("http://", "https://", "~/", "/")


def refs_from_text(text):
    """Every path-like token of a text that could be a literal repo path."""
    for match in TOKEN.finditer(text):
        tok = match.group(1)
        if tok.startswith(SKIP_PREFIX):
            continue
        if "{" in tok or "*" in tok:  # placeholders and globs, not literal paths
            continue
        yield tok


def submodule_paths(root):
    """The paths .gitmodules declares: their files belong to another repository, and a checkout
    without `git submodule update` (CI, a fresh clone) leaves them empty."""
    gitmodules = root / ".gitmodules"
    if not gitmodules.is_file():
        return []
    found = re.findall(r"^\s*path\s*=\s*(\S+)", gitmodules.read_text(encoding="utf-8"), re.M)
    return [p.rstrip("/") + "/" for p in found]


def check(root):
    """Dangling references under root, as 'source → token' lines."""
    tops = {p.name for p in root.iterdir()}
    submodules = submodule_paths(root)
    problems = []

    def verify(tok, origin):
        if tok.split("/")[0] not in tops:  # a word in prose, not a repo path
            return
        if tok.startswith(tuple(submodules)):  # another repository's file
            return
        if not (root / tok).exists():
            problems.append(f"{origin} → '{tok}' does not exist")

    for rel in SOURCES:
        src = root / rel
        if not src.exists():
            if rel in REQUIRED_SOURCES:
                problems.append(f"the source itself is MISSING: {rel}")
            continue
        for tok in refs_from_text(src.read_text(encoding="utf-8")):
            verify(tok, rel)

    for rel in JSON_SOURCES:
        src = root / rel
        if not src.exists():
            continue
        data = json.loads(src.read_text(encoding="utf-8"))
        for inst in data.get("instructions", []):
            verify(inst, rel)
        for cfg in data.get("mcp", {}).values():
            for part in cfg.get("command", []):
                if isinstance(part, str) and "/" in part and part.endswith((".py", ".sh")):
                    verify(part, rel)

    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Integrity gate for the repo's file references")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()

    problems = sorted(set(check(root)))
    if problems:
        print("check_references: dangling references:", file=sys.stderr)
        for p in problems:
            print(f"  ✗ {p}", file=sys.stderr)
        print(
            f"check_references: {len(problems)} broken reference(s) — commit blocked",
            file=sys.stderr,
        )
        return 1
    if not args.quiet:
        print("check_references: OK — every reference exists")
    return 0


if __name__ == "__main__":
    sys.exit(main())

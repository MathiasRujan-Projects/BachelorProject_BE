#!/usr/bin/env python3
"""Check relative markdown links under a repo root. Exits 1 if any target is missing."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

LINK_RE = re.compile(r"\]\(([^)#\s][^)#]*)(?:#[^)]*)?\)")


def check_repo(root: Path) -> tuple[int, int]:
    broken: list[str] = []
    checked = 0
    for md in root.rglob("*.md"):
        if ".git" in md.parts:
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        for m in LINK_RE.finditer(text):
            target = unquote(m.group(1).strip())
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            checked += 1
            dest = (md.parent / target).resolve()
            try:
                dest.relative_to(root.resolve())
            except ValueError:
                continue
            if not dest.exists():
                broken.append(f"{md.relative_to(root)} -> {target}")
    return checked, broken


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    checked, broken = check_repo(root)
    print(f"checked {checked} relative links")
    for line in broken:
        print(f"BROKEN: {line}")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
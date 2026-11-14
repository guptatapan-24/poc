#!/usr/bin/env python3
"""Fail if any word from a word-list file appears in the tree (case-insensitive, word boundaries).

Usage: python scripts/check_names.py WORDLIST_FILE [ROOT]

The list is an argument on purpose: it is never stored in this repository. One word or phrase per line.
"""

import re
import sys
from pathlib import Path

SKIP = {".git", ".venv", "__pycache__", ".pytest_cache", ".adk"}


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    words = [w.strip() for w in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if w.strip()]
    root = Path(sys.argv[2] if len(sys.argv) > 2 else ".")
    pattern = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])" for w in words), re.I)
    hits = files = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or SKIP & set(path.relative_to(root).parts):
            continue
        files += 1
        text = path.read_text(encoding="utf-8", errors="ignore")
        for i, line in enumerate([path.name, *text.splitlines()]):
            for m in pattern.finditer(line):
                hits += 1
                print(f"{path.relative_to(root)}:{i}: {m.group(0)}")
    print(f"scanned {files} files, {len(words)} words, {hits} hits")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())

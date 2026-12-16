"""Fail if a forbidden name appears in the demo or CI files.

Patterns are written with character classes so this file does not match itself.
The root README.md (case-study prose, maintained separately) is not scanned.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN = [ROOT / "demo", ROOT / ".github"]
SKIP_DIRS = {".venv", ".scratch", "data", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git"}
SKIP_SUFFIX = {".png", ".gif", ".jpg", ".sqlite3", ".pyc"}
PATTERNS = [
    re.compile(r"h[o]t[\s_-]?d[i]sk", re.I),          # vendor name
    re.compile(r"\bh[d][_ -]?[i]ntelligent", re.I),   # product name (allowed only in root README prose)
    re.compile(r"\bH[D]_"),                            # identifier prefix
    re.compile(r"\bt[p]s[\s_-]?\d{3,4}\b", re.I),      # instrument model numbers
]


def main() -> int:
    hits = []
    for base in SCAN:
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix in SKIP_SUFFIX or SKIP_DIRS & set(path.parts):
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(errors="ignore")
            for pat in PATTERNS:
                for m in pat.finditer(text):
                    line = text.count("\n", 0, m.start()) + 1
                    hits.append(f"{path.relative_to(ROOT)}:{line}: {m.group(0)!r}")
    for h in hits:
        print(h)
    print(f"clean-room check: {len(hits)} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())

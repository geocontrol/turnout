"""Write latest.json, the file turnout/update.py fetches.

    python scripts/make_latest_json.py [output-path]

The release workflow attaches it to every GitHub Release, so
`releases/latest/download/latest.json` (update.FEED) always names the newest
published version. It carries the version, the release page and one line of
notes taken from CHANGELOG, and nothing that identifies anyone.

The version is read from turnout/__init__.py as text rather than imported,
so this runs on a bare Python with none of Turnout's dependencies.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASES = "https://github.com/geocontrol/turnout/releases/tag/v{version}"


def version() -> str:
    text = (ROOT / "turnout" / "__init__.py").read_text()
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("no __version__ in turnout/__init__.py")
    return m.group(1)


def notes(for_version: str) -> str:
    """The first bullet under this version's heading in CHANGELOG, if any."""
    try:
        lines = (ROOT / "CHANGELOG").read_text().splitlines()
    except OSError:
        return ""
    inside = False
    for line in lines:
        if line.startswith("## "):
            inside = line[3:].split()[0] == for_version
            continue
        if inside and line.lstrip().startswith("* "):
            first = line.lstrip()[2:].strip()
            # A bullet may wrap onto indented lines; join them.
            idx = lines.index(line)
            for more in lines[idx + 1:]:
                if more.startswith("  ") and not more.lstrip().startswith("* "):
                    first += " " + more.strip()
                else:
                    break
            return first
    return ""


def build(v: str | None = None) -> dict:
    v = v or version()
    return {"version": v, "url": RELEASES.format(version=v), "notes": notes(v)}


def main(argv: list[str]) -> int:
    out = Path(argv[1]) if len(argv) > 1 else Path("latest.json")
    data = build()
    out.write_text(json.dumps(data, indent=2) + "\n")
    print(f"{out} written for {data['version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

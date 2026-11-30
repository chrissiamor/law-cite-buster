#!/usr/bin/env python3
"""Convert Free Law Project's reporters-db into Law-Cite-Buster's compact data file.

Why vendor the data instead of depending on the package: Law-Cite-Buster ships with
no required dependencies so that it runs in a browser through Pyodide, and so
that the format checks work on a machine with no package access at all. The
reporter table is the one piece of real-world data those offline checks need,
and reporters-db is BSD-2-Clause, so the data can be redistributed with its
notice intact.

Usage:

    git clone --depth 1 https://github.com/freelawproject/reporters-db
    python tools/import_reporters.py reporters-db lawcitebuster/data/reporters.json

Run it again to refresh. ``reporters.py`` falls back to its small built-in
table if the generated file is missing, so the package never depends on this
script having been run.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import sys

LICENSE_NOTICE = (
    "Reporter data derived from Free Law Project's reporters-db "
    "(https://github.com/freelawproject/reporters-db), used under the "
    "BSD 2-Clause License. Copyright (c) 2014, Free Law Project. All rights "
    "reserved. Redistributions must retain this notice, the list of "
    "conditions and the disclaimer; see LICENSES/reporters-db.txt."
)


def _year(value: object) -> int | None:
    """reporters-db stores ISO timestamps; Law-Cite-Buster only needs the year."""
    if not value:
        return None
    text = str(value)
    try:
        return int(text[:4])
    except ValueError:
        return None


def convert(repo: str) -> dict:
    path = os.path.join(repo, "reporters_db", "data", "reporters.json")
    if not os.path.exists(path):
        raise SystemExit(f"not found: {path}\nIs {repo} a reporters-db checkout?")

    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)

    editions: list[dict] = []
    variations: dict[str, str] = {}
    seen: set[str] = set()

    for family, variants in sorted(raw.items()):
        for variant in variants:
            cite_type = variant.get("cite_type") or ""
            name = variant.get("name") or ""
            for cite, span in (variant.get("editions") or {}).items():
                if cite in seen:
                    continue
                seen.add(cite)
                editions.append(
                    {
                        "cite": cite,
                        "name": name,
                        "family": family,
                        "type": cite_type,
                        "start": _year((span or {}).get("start")),
                        "end": _year((span or {}).get("end")),
                    }
                )
            # Spelling variants seen in the wild, mapped to the canonical cite.
            for wrong, right in (variant.get("variations") or {}).items():
                target = right if isinstance(right, str) else None
                if target:
                    variations.setdefault(wrong, target)

    return {
        "_license": LICENSE_NOTICE,
        "_source": "freelawproject/reporters-db",
        "_generated": _dt.date.today().isoformat(),
        "_note": (
            "Year spans are authoritative and are what the "
            "series_year_consistent check relies on. Volume ceilings are NOT "
            "in this data; reporters.py keeps its own approximate ceilings for "
            "the reporters it knows, and skips the volume check for the rest "
            "rather than inventing a limit."
        ),
        "editions": editions,
        "variations": variations,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    repo, out = argv[1], argv[2]
    data = convert(repo)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    with_years = sum(1 for e in data["editions"] if e["start"])
    print(
        f"wrote {out}: {len(data['editions'])} editions "
        f"({with_years} with year spans), {len(data['variations'])} variations, "
        f"{os.path.getsize(out) // 1024} KB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

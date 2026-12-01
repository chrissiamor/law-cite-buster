"""A curated overlay of known negative treatment.

Not used by any check at present: negative_treatment was removed from the
suite in November 2026, because without a citator it could only report
unverified. The data and the overlay are kept so that restoring a check that
flags these well-known overrulings is a small, deliberate change.

No free source reports whether a case has been overruled.  CourtListener does
not, the eCFR has nothing to say about case law, and commercial citators are
the only complete answer.  That left ``negative_treatment`` permanently
unverified, which is honest but unhelpful for the cases a drafter is most
likely to get wrong -- the famous ones, cited from memory years after they
stopped being good law.

This module closes part of that gap with a shipped list of well-known
overrulings.  Two properties keep it honest:

* A citation **in** the list produces a real failure, naming the overruling
  case.
* A citation **not in** the list stays ``UNVERIFIED``.  The overlay never
  converts silence into a pass, because the list is partial by construction
  and absence from it is evidence of nothing.

It is not a citator and does not replace one.  What it buys is that
``Chevron`` and ``Roe`` can no longer sail through a report unremarked.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from typing import Any

from .providers import case_key

_DATA = os.path.join(os.path.dirname(__file__), "data", "treatment.json")
_CITE_RE = re.compile(r"^\s*(?P<volume>\d{1,4})\s+(?P<reporter>.+?)\s+(?P<page>\d{1,5})\s*$")


@lru_cache(maxsize=1)
def _load() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Return ``(by_key, metadata)``, loaded once."""
    try:
        with open(_DATA, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}, {}

    index: dict[str, dict[str, Any]] = {}
    for entry in payload.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        m = _CITE_RE.match(str(entry.get("cite", "")))
        if not m:
            continue
        key = case_key(m.group("volume"), m.group("reporter"), m.group("page"))
        index[key] = entry

    meta = {k: v for k, v in payload.items() if k.startswith("_")}
    return index, meta


def known_treatment(volume: int | str, reporter: str, page: int | str) -> list[str] | None:
    """Recorded negative treatment for a citation, or None if not listed."""
    index, _ = _load()
    entry = index.get(case_key(volume, reporter, page))
    if not entry:
        return None
    return list(entry.get("treatment") or []) or None


def size() -> int:
    index, _ = _load()
    return len(index)


def metadata() -> dict[str, Any]:
    _, meta = _load()
    return dict(meta)


def apply_to(authority: Any) -> bool:
    """Attach known treatment to an :class:`Authority` in place.

    Returns True if the overlay had something to say.  When it does, the
    authority is also marked as tracking treatment, so the check reports a
    real failure rather than an unverified.  When it does not, the authority
    is left exactly as it was -- still unverified if its provider had no data.
    """
    if authority is None or getattr(authority, "treatment", None):
        return False
    m = _CITE_RE.match(str(getattr(authority, "cite", "")))
    if not m:
        return False
    found = known_treatment(m.group("volume"), m.group("reporter"), m.group("page"))
    if not found:
        return False
    authority.treatment = found
    authority.tracks_treatment = True
    raw = getattr(authority, "raw", None)
    if isinstance(raw, dict):
        raw["tracks_treatment"] = True
        raw["treatment_source"] = "lawcitebuster curated list (partial; not a citator)"
    return True

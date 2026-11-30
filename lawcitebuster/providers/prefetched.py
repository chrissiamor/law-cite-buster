"""A library built from lookups someone else already performed.

This exists so the browser build can use the citation proxy without
reimplementing any check logic in JavaScript.  The front end fetches answers
for a list of citations, hands them back, and this provider replays them to
the ordinary check suite.  ``case_name_matches``, ``year_matches``,
``court_matches`` and the rest then work exactly as they do on the command
line, against the same tested code.

What it deliberately does not claim:

* ``tracks_treatment`` is never set, so ``negative_treatment`` stays
  unverified.  CourtListener does not report overruling, and a provider that
  silently passed that check would be asserting a case is good law on no
  evidence at all.
* no opinion text is carried, so ``quote_supported`` stays unverified rather
  than failing every quotation for want of a haystack.
* ``comprehensive`` defaults to False and must be set deliberately by the
  caller that knows where the answers came from.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from . import Authority, LookupResult, case_key

_CITE_RE = re.compile(r"^\s*(?P<volume>\d{1,4})\s+(?P<reporter>.+?)\s+(?P<page>\d{1,5})\s*$")


class PrefetchedProvider:
    """Replays lookup answers supplied by the caller.

    ``results`` is a list of dicts in the shape the citation proxy returns::

        {"citation": "410 U.S. 113", "status": "found",
         "case_name": "Roe v. Wade", "court": "Supreme Court of the ...",
         "date_filed": "1973-01-22", "url": "https://..."}

    ``status`` is ``found``, ``not_found`` or ``unavailable``.  Anything else,
    or a malformed entry, is treated as ``unavailable``: a garbled answer must
    never read as a denial.
    """

    name = "prefetched"

    def __init__(
        self,
        results: Iterable[dict[str, Any]],
        comprehensive: bool = False,
        source: str | None = None,
    ) -> None:
        self._comprehensive = comprehensive
        self.source = source or self.name
        self._found: dict[str, Authority] = {}
        self._missing: dict[str, str] = {}
        self._unavailable: dict[str, str] = {}
        self._load(results)

    def _load(self, results: Iterable[dict[str, Any]]) -> None:
        for entry in results or []:
            if not isinstance(entry, dict):
                continue
            citation = str(entry.get("citation") or "").strip()
            m = _CITE_RE.match(citation)
            if not m:
                continue
            key = case_key(m.group("volume"), m.group("reporter"), m.group("page"))
            status = str(entry.get("status") or "").lower()

            if status == "found":
                year = entry.get("year")
                date_filed = entry.get("date_filed")
                if year is None and date_filed:
                    try:
                        year = int(str(date_filed)[:4])
                    except ValueError:
                        year = None
                text = entry.get("text")
                # text_is_complete must be explicit. A truncated opinion that
                # claimed completeness would make quote_supported FAIL a quote
                # that sits in the part that was cut off -- asserting a
                # fabrication on missing evidence, the worst error this tool
                # could make. Absent the flag, treat text as an excerpt.
                complete = bool(entry.get("text_is_complete")) and bool(text)
                self._found[key] = Authority(
                    cite=citation,
                    case_name=entry.get("case_name"),
                    court=entry.get("court"),
                    year=year,
                    date_filed=date_filed,
                    first_page=entry.get("first_page"),
                    last_page=entry.get("last_page"),
                    url=entry.get("url"),
                    source=self.source,
                    text=text if isinstance(text, str) and text.strip() else None,
                    text_is_complete=complete,
                    # Treatment is never populated here: no free case-law
                    # source reports it. The curated overlay in
                    # lawcitebuster.treatment fills in what it can, and anything
                    # it does not list stays unverified.
                    treatment=[],
                    raw={"via": self.source, "truncated": bool(entry.get("truncated"))},
                )
            elif status == "not_found":
                self._missing[key] = str(
                    entry.get("detail") or f"no case at this citation in {self.source}"
                )
            else:
                self._unavailable[key] = str(
                    entry.get("detail") or "lookup did not complete"
                )

    @property
    def comprehensive(self) -> bool:
        return self._comprehensive

    @property
    def size(self) -> int:
        return len(self._found) + len(self._missing)

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        key = case_key(volume, reporter, page)
        if key in self._found:
            return LookupResult.hit(self._found[key], provider=self.source)
        if key in self._missing:
            return LookupResult.missing(self._missing[key], provider=self.source)
        if key in self._unavailable:
            return LookupResult.unavailable(self._unavailable[key], provider=self.source)
        # Not asked about at all: unknown, not absent.
        return LookupResult.unavailable(
            "this citation was not submitted for lookup", provider=self.source
        )

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        return LookupResult.unavailable(
            f"{self.source} returns case law only", provider=self.source
        )

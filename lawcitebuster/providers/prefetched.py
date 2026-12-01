"""A library built from lookups someone else already performed.

This exists so the browser build can use the citation proxy without
reimplementing any check logic in JavaScript.  The front end fetches answers
for a list of citations, hands them back, and this provider replays them to
the ordinary check suite.  ``case_name_matches``, ``year_matches``,
``court_matches`` and the rest then work exactly as they do on the command
line, against the same tested code.

What it deliberately does not claim:

* ``tracks_treatment`` is never set. There is no check for treatment, and
  nothing here may imply a case is still good law.  CourtListener does not report overruling, and a provider that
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

from . import Authority, LookupResult, Version, case_key

_CITE_RE = re.compile(r"^\s*(?P<volume>\d{1,4})\s+(?P<reporter>.+?)\s+(?P<page>\d{1,5})\s*$")


def _page(value: Any) -> int | None:
    """A page number from the proxy, or None. Anything that is not a plausible
    page is dropped rather than trusted, so nonsense cannot become a range."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value < 100_000 else None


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
        # Messages name the library the answer came from ("CourtListener"),
        # not this class's internal name.
        self.name = self.source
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
                    first_page=_page(entry.get("first_page")),
                    last_page=_page(entry.get("last_page")),
                    url=entry.get("url"),
                    source=self.source,
                    deferred=bool(entry.get("deferred")),
                    pages_source=(entry.get("pages_source")
                                  if isinstance(entry.get("pages_source"), str) else None),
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
            "covers case law only, not statutes or regulations", provider=self.source
        )



# ---------------------------------------------------------------------------
# Regulations: eCFR answers replayed the same way
# ---------------------------------------------------------------------------

#: A trailing run of paragraph designators, "(b)" or "(c)(3)(ii)", which name a
#: paragraph inside a section rather than the section itself. eCFR is queried
#: by section, so "60.4(b)" is asked about as "60.4". A designator that is part
#: of the section's own identifier, as in "1.501(c)(3)-1", is not at the end
#: and is kept.
_PARAGRAPH_TAIL = re.compile(r"(\([A-Za-z0-9]{1,4}\))+$")

#: The shape of a CFR section identifier, checked here and again in the Worker.
CFR_SECTION_RE = re.compile(r"^\d{1,5}\.\d{1,6}[A-Za-z0-9().\-]{0,20}$")


def cfr_base_section(section: str) -> str:
    return _PARAGRAPH_TAIL.sub("", re.sub(r"\s+", "", str(section or "")))


def cfr_key(title: Any, section: str) -> str:
    return f"{int(title)}:{cfr_base_section(section)}"


class PrefetchedStatuteProvider:
    """Replays eCFR answers the front end fetched through the proxy.

    The proxy returns each section's full amendment history: the date of every
    version eCFR records, whether it was substantive, and whether the section
    was removed. Python turns that into Version records and the ordinary
    temporal checks do the rest, so the comparison against the document's date
    happens here, in the browser. The document's date is never sent anywhere.

    Two choices that keep it honest:

    *   eCFR's point-in-time history begins in January 2017, so the earliest
        record is when the history starts, not an amendment. Its start date is
        left unknown, so it is never counted as a change the document missed.
    *   Editorial versions, which eCFR marks non-substantive, are left out of
        the amendment record. A corrected typo is not law changing under a
        brief.

    It covers the C.F.R. only. Every other code reports "unavailable", never
    "not found", so a United States Code section is never accused of not
    existing because a regulations database has no record of it.
    """

    name = "eCFR"

    def __init__(self, results: Iterable[dict[str, Any]] | None = None) -> None:
        self._found: dict[str, Authority] = {}
        self._missing: dict[str, str] = {}
        self._unavailable: dict[str, str] = {}
        self._load(results or [])

    @property
    def comprehensive(self) -> bool:
        # The eCFR is the official edition of the C.F.R. A section it has no
        # history for, on a title it does publish, does not exist.
        return True

    @property
    def size(self) -> int:
        return len(self._found) + len(self._missing)

    def _load(self, results: Iterable[dict[str, Any]]) -> None:
        for entry in results:
            if not isinstance(entry, dict):
                continue
            try:
                title = int(entry.get("title"))
            except (TypeError, ValueError):
                continue
            section = cfr_base_section(entry.get("section") or "")
            if not (1 <= title <= 50) or not CFR_SECTION_RE.match(section):
                continue
            key = cfr_key(title, section)
            status = str(entry.get("status") or "").lower()

            if status == "found":
                authority = self._authority(title, section, entry)
                if authority is None:
                    self._unavailable[key] = "eCFR answer was incomplete"
                else:
                    self._found[key] = authority
            elif status == "not_found":
                self._missing[key] = str(
                    entry.get("detail")
                    or f"eCFR has no {title} C.F.R. § {section}"
                )
            else:
                self._unavailable[key] = str(entry.get("detail") or "eCFR lookup did not complete")

    def _authority(self, title: int, section: str, entry: dict[str, Any]) -> Authority | None:
        as_of = str(entry.get("as_of") or "")
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", as_of):
            return None

        records = []
        for v in entry.get("versions") or []:
            if not isinstance(v, dict):
                continue
            date = str(v.get("date") or "")
            if re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                records.append(
                    (date, v.get("substantive") is not False, bool(v.get("removed")))
                )
        if not records:
            return None
        records.sort()

        removed_on = records[-1][0] if records[-1][2] else None
        substantive = [r for r in records if r[1]]
        if not substantive:
            substantive = records[:1]

        text = entry.get("text")
        text = text if isinstance(text, str) and text.strip() else None

        versions: list[Version] = []
        for i, (date, _, _removed) in enumerate(substantive):
            is_last = i == len(substantive) - 1
            versions.append(
                Version(
                    text=(text or "") if is_last else "",
                    # The first record is where eCFR's history begins. Leaving
                    # its start unknown keeps it out of amendments_after().
                    effective_from=None if i == 0 else date,
                    effective_to=None if is_last else substantive[i + 1][0],
                    # The finding already lists the amendment dates; a note
                    # repeating each one doubled every message.
                    note="earliest version in eCFR history" if i == 0 else "",
                )
            )

        return Authority(
            cite=f"{title} C.F.R. § {section}",
            text=text,
            text_is_complete=bool(text) and bool(entry.get("text_is_complete")),
            date_filed=as_of,
            url=f"https://www.ecfr.gov/current/title-{title}/section-{section}",
            source=self.name,
            versions=versions,
            tracks_versions=True,
            repealed_on=removed_on,
            raw={"as_of": as_of, "via": "ecfr", "editorial_versions":
                 len(records) - len([r for r in records if r[1]])},
        )

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        return LookupResult.unavailable("eCFR covers regulations only", provider=self.name)

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        if code.replace(".", "").replace(" ", "").upper() != "CFR":
            other = "the U.S. Code" if code.replace(".", "").replace(" ", "").upper() == "USC" \
                else code.rstrip(".")
            return LookupResult.unavailable(
                f"covers federal regulations only, not {other}", provider=self.name
            )
        try:
            key = cfr_key(title, section)
        except (TypeError, ValueError):
            return LookupResult.unavailable("no title number to look up", provider=self.name)
        if key in self._found:
            return LookupResult.hit(self._found[key], provider=self.name)
        if key in self._missing:
            return LookupResult.missing(self._missing[key], provider=self.name)
        if key in self._unavailable:
            return LookupResult.unavailable(self._unavailable[key], provider=self.name)
        return LookupResult.unavailable(
            "this section was not submitted for lookup", provider=self.name
        )

"""Reporter metadata used for offline plausibility checks.

If Free Law Project's ``reporters-db`` is installed it is used as the source of
truth and this table only supplies the series year spans.  Without it, the
built-in table below is used.

The table is deliberately coarse.  ``last_volume`` figures are approximate
ceilings that drift as new volumes are published, so they are only ever used to
reject *implausible* volume numbers (off by a large factor), never to reject a
citation for being one volume ahead of this table.  The year spans, by
contrast, are stable historical facts: no case in ``F.2d`` was decided in 2015,
and that kind of mismatch is one of the most reliable signals of a fabricated
citation.
"""

from __future__ import annotations

import re

import json
import os
from dataclasses import dataclass

#: Volume numbers above ``last_volume * VOLUME_TOLERANCE`` are called
#: implausible.  Generous on purpose: a false accusation is worse than a miss.
VOLUME_TOLERANCE = 1.25

#: Citations may carry a year one off the series boundary because volumes
#: straddle calendar years and opinions are sometimes published late.
YEAR_GRACE = 2


@dataclass(frozen=True)
class Reporter:
    """One reporter series."""

    cite: str
    name: str
    first_year: int
    last_year: int | None  # None = still being published
    last_volume: int | None  # approximate; see module docstring
    jurisdiction: str = ""
    #: Other series of the same reporter, for "wrong series" suggestions.
    family: str = ""

    def covers_year(self, year: int) -> bool:
        if year < self.first_year - YEAR_GRACE:
            return False
        if self.last_year is not None and year > self.last_year + YEAR_GRACE:
            return False
        return True

    def volume_plausible(self, volume: int) -> bool:
        if volume < 1:
            return False
        if self.last_volume is None:
            return True
        return volume <= self.last_volume * VOLUME_TOLERANCE


def _r(*args, **kwargs) -> Reporter:
    return Reporter(*args, **kwargs)


# fmt: off
_TABLE: tuple[Reporter, ...] = (
    # --- federal ---------------------------------------------------------
    _r("U.S.",        "United States Reports",            1790, None, 605, "scotus", "U.S."),
    _r("S. Ct.",      "Supreme Court Reporter",           1882, None, 146, "scotus", "S. Ct."),
    _r("L. Ed.",      "Lawyers' Edition",                 1790, 1956, 100, "scotus", "L. Ed."),
    _r("L. Ed. 2d",   "Lawyers' Edition, 2d",             1956, None, 220, "scotus", "L. Ed."),
    _r("F.",          "Federal Reporter",                 1880, 1924, 300, "federal", "F."),
    _r("F.2d",        "Federal Reporter, 2d",             1924, 1993, 999, "federal", "F."),
    _r("F.3d",        "Federal Reporter, 3d",             1993, 2021, 1000, "federal", "F."),
    _r("F.4th",       "Federal Reporter, 4th",            2021, None, 130, "federal", "F."),
    _r("F. Supp.",    "Federal Supplement",               1932, 1998, 999, "federal", "F. Supp."),
    _r("F. Supp. 2d", "Federal Supplement, 2d",           1998, 2014, 999, "federal", "F. Supp."),
    _r("F. Supp. 3d", "Federal Supplement, 3d",           2014, None, 760, "federal", "F. Supp."),
    _r("F.R.D.",      "Federal Rules Decisions",          1938, None, 350, "federal", "F.R.D."),
    _r("F. App'x",    "Federal Appendix",                 2001, 2021, 860, "federal", "F. App'x"),
    _r("B.R.",        "Bankruptcy Reporter",              1979, None, 660, "federal", "B.R."),
    _r("T.C.",        "Tax Court Reports",                1942, None, 165, "federal", "T.C."),
    _r("Fed. Cl.",    "Federal Claims Reporter",          1992, None, 175, "federal", "Fed. Cl."),
    _r("Vet. App.",   "Veterans Appeals Reporter",        1990, None, 40, "federal", "Vet. App."),
    _r("U.S. App. D.C.", "U.S. Court of Appeals, D.C.",   1941, None, 420, "federal", "U.S. App. D.C."),
    # --- regional --------------------------------------------------------
    _r("A.",          "Atlantic Reporter",                1885, 1938, 200, "regional", "A."),
    _r("A.2d",        "Atlantic Reporter, 2d",            1938, 2010, 999, "regional", "A."),
    _r("A.3d",        "Atlantic Reporter, 3d",            2010, None, 330, "regional", "A."),
    _r("N.E.",        "North Eastern Reporter",           1885, 1936, 200, "regional", "N.E."),
    _r("N.E.2d",      "North Eastern Reporter, 2d",       1936, 2014, 999, "regional", "N.E."),
    _r("N.E.3d",      "North Eastern Reporter, 3d",       2014, None, 250, "regional", "N.E."),
    _r("N.W.",        "North Western Reporter",           1879, 1941, 300, "regional", "N.W."),
    _r("N.W.2d",      "North Western Reporter, 2d",       1941, 2023, 999, "regional", "N.W."),
    _r("N.W.3d",      "North Western Reporter, 3d",       2023, None, 30, "regional", "N.W."),
    _r("P.",          "Pacific Reporter",                 1883, 1931, 300, "regional", "P."),
    _r("P.2d",        "Pacific Reporter, 2d",             1931, 2000, 999, "regional", "P."),
    _r("P.3d",        "Pacific Reporter, 3d",             2000, None, 560, "regional", "P."),
    _r("S.E.",        "South Eastern Reporter",           1887, 1939, 200, "regional", "S.E."),
    _r("S.E.2d",      "South Eastern Reporter, 2d",       1939, None, 905, "regional", "S.E."),
    _r("S.W.",        "South Western Reporter",           1886, 1928, 300, "regional", "S.W."),
    _r("S.W.2d",      "South Western Reporter, 2d",       1928, 1999, 999, "regional", "S.W."),
    _r("S.W.3d",      "South Western Reporter, 3d",       1999, None, 700, "regional", "S.W."),
    _r("So.",         "Southern Reporter",                1887, 1941, 200, "regional", "So."),
    _r("So. 2d",      "Southern Reporter, 2d",            1941, 2008, 999, "regional", "So."),
    _r("So. 3d",      "Southern Reporter, 3d",            2008, None, 400, "regional", "So."),
    # --- selected state --------------------------------------------------
    _r("Cal. Rptr.",    "California Reporter",            1959, 1991, 285, "cal", "Cal. Rptr."),
    _r("Cal. Rptr. 2d", "California Reporter, 2d",        1991, 2003, 135, "cal", "Cal. Rptr."),
    _r("Cal. Rptr. 3d", "California Reporter, 3d",        2003, None, 330, "cal", "Cal. Rptr."),
    _r("Cal. 2d",       "California Reports, 2d",         1934, 1969, 71, "cal", "Cal."),
    _r("Cal. 3d",       "California Reports, 3d",         1969, 1991, 54, "cal", "Cal."),
    _r("Cal. 4th",      "California Reports, 4th",        1991, 2016, 62, "cal", "Cal."),
    _r("Cal. 5th",      "California Reports, 5th",        2016, None, 20, "cal", "Cal."),
    _r("N.Y.S.",        "New York Supplement",            1888, 1937, 300, "ny", "N.Y.S."),
    _r("N.Y.S.2d",      "New York Supplement, 2d",        1937, 2015, 999, "ny", "N.Y.S."),
    _r("N.Y.S.3d",      "New York Supplement, 3d",        2015, None, 230, "ny", "N.Y.S."),
    _r("N.Y.2d",        "New York Reports, 2d",           1956, None, 42, "ny", "N.Y."),
    _r("N.Y.3d",        "New York Reports, 3d",           2003, None, 45, "ny", "N.Y."),
    _r("Ill. 2d",       "Illinois Reports, 2d",           1951, None, 240, "ill", "Ill."),
    _r("Mass.",         "Massachusetts Reports",          1804, None, 495, "mass", "Mass."),
    _r("Tex.",          "Texas Reports",                  1846, 1962, 163, "tex", "Tex."),
    _r("Pa.",           "Pennsylvania State Reports",     1845, None, 670, "pa", "Pa."),
)
# fmt: on


def _normalize(cite: str) -> str:
    """Collapse whitespace and unify common punctuation variants."""
    out = " ".join(cite.split())
    out = out.replace("’", "'").replace("‘", "'")
    return out.strip().rstrip(",")


_SQUASH = str.maketrans("", "", " .'")

# ---------------------------------------------------------------------------
# vendored data from Free Law Project's reporters-db
# ---------------------------------------------------------------------------

_DATA = os.path.join(os.path.dirname(__file__), "data", "reporters.json")

#: Volume ceilings, which reporters-db does not carry. Taken from the built-in
#: table above. A reporter with no ceiling here simply skips the volume check
#: rather than being measured against an invented limit.
_CEILINGS: dict[str, int] = {
    _normalize(r.cite): r.last_volume for r in _TABLE if r.last_volume
}

#: The built-in table doubles as a curated override layer for the reporters a
#: brief is most likely to cite.
#:
#: The vendored spans are good across 1,300 series, but a few boundaries in
#: the long tail are looser or earlier than the ones hand-checked above --
#: reporters-db ends F. Supp. in 1988, for instance, where the series ran to
#: 1998. On a high-traffic reporter a span that closes too early produces
#: false accusations against perfectly good citations, which is the one
#: failure mode worth spending curation on. So for these reporters the
#: hand-verified span wins and the vendored data fills the rest.
_SPAN_OVERRIDES: dict[str, tuple[int, int | None]] = {
    _normalize(r.cite): (r.first_year, r.last_year) for r in _TABLE
}

#: First-year corrections applied on top of the vendored data.
#:
#: reporters-db dates the "U.S." edition from 1875, when United States Reports
#: took that name. But practitioners cite the earlier nominative volumes in
#: U.S. form as a matter of course -- Marbury is "5 U.S. (1 Cranch) 137
#: (1803)" -- so dating the edition from 1875 would make the single most
#: famous citation in American law fail the year check. The nominative
#: reporters it supersedes run from 1790.
_FIRST_YEAR_OVERRIDES: dict[str, int] = {"U.S.": 1790}


def _load_vendored() -> tuple[tuple[Reporter, ...], dict[str, str]]:
    """Load the generated reporter table, or return empty on any problem."""
    try:
        with open(_DATA, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return (), {}

    out: list[Reporter] = []
    for entry in payload.get("editions") or []:
        cite = _normalize(str(entry.get("cite") or ""))
        if not cite:
            continue
        start = entry.get("start")
        if not isinstance(start, int):
            continue  # a series with no start year cannot be year-checked
        end = entry.get("end") if isinstance(entry.get("end"), int) else None
        if cite in _SPAN_OVERRIDES:
            start, end = _SPAN_OVERRIDES[cite]
        out.append(
            Reporter(
                cite=cite,
                name=str(entry.get("name") or ""),
                first_year=_FIRST_YEAR_OVERRIDES.get(cite, start),
                last_year=end,
                last_volume=_CEILINGS.get(cite),
                jurisdiction=str(entry.get("type") or ""),
                family=_normalize(str(entry.get("family") or cite)),
            )
        )
    variations = {
        _normalize(k): _normalize(v)
        for k, v in (payload.get("variations") or {}).items()
        if isinstance(k, str) and isinstance(v, str)
    }
    return tuple(out), variations


_VENDORED, _VARIATIONS = _load_vendored()

#: The table actually in use: the full vendored set when present, otherwise the
#: small built-in one, so the package works with the data file absent.
_ACTIVE: tuple[Reporter, ...] = _VENDORED or _TABLE

#: True when running on the full Free Law Project dataset.
HAS_FULL_DATA: bool = bool(_VENDORED)

#: Lookup by exact citation string.
BY_CITE: dict[str, Reporter] = {}
for _rep in _ACTIVE:
    BY_CITE.setdefault(_normalize(_rep.cite), _rep)

#: Lookup by a squashed key ("f2d", "fsupp2d") so spacing and dots do not matter.
BY_KEY: dict[str, Reporter] = {}
for _rep in _ACTIVE:
    BY_KEY.setdefault(_normalize(_rep.cite).translate(_SQUASH).lower(), _rep)

#: Spelling variants from reporters-db ("F 2d" -> "F.2d"), heavily filtered.
#:
#: Two filters, both load-bearing. A variant is dropped when its squashed form
#: is itself a real edition, because 53 of them collide that way and the
#: collisions are dangerous rather than merely useless: reporters-db lists
#: "B.R." as a variant of "Balt. C. Rep.", so an unfiltered table resolves
#: every Bankruptcy Reporter citation to a 19th-century Baltimore reporter and
#: then fails it on the year check. A real edition must always beat a variant
#: spelling of a different one. A variant is also dropped when it adds nothing
#: over squashing, which already handles spacing and dots ("F 2d" and "F. 2d"
#: both squash to "f2d" and find F.2d without any variant table).
BY_VARIATION: dict[str, str] = {}
_EDITION_KEYS = {_normalize(r.cite).translate(_SQUASH).lower() for r in _ACTIVE}
for _wrong, _right in _VARIATIONS.items():
    _key = _wrong.translate(_SQUASH).lower()
    if _key in _EDITION_KEYS:
        continue  # a real edition owns this key
    if _key == _right.translate(_SQUASH).lower():
        continue  # squashing already resolves it
    BY_VARIATION.setdefault(_key, _right)

#: Hand-written variants that are common in the wild but not in the table.
ALIASES: dict[str, str] = {
    "us": "U.S.",
    "ussupct": "S. Ct.",
    "sct": "S. Ct.",
    "led2d": "L. Ed. 2d",
    "fed": "F.",
    "f2nd": "F.2d",
    "f3rd": "F.3d",
    "f4th": "F.4th",
    "fsupp": "F. Supp.",
    "fsupp2nd": "F. Supp. 2d",
    "frd": "F.R.D.",
    "fappx": "F. App'x",
    "fedappx": "F. App'x",
    "so2nd": "So. 2d",
    "ne2nd": "N.E.2d",
    "nw2nd": "N.W.2d",
    "sw2nd": "S.W.2d",
    "se2nd": "S.E.2d",
    "a2nd": "A.2d",
    "p2nd": "P.2d",
    "nys2nd": "N.Y.S.2d",
    "calrptr2nd": "Cal. Rptr. 2d",
}


def lookup(cite: str) -> Reporter | None:
    """Find a reporter by citation string, tolerating spacing and dots.

    Tried in order: exact match, squashed match, the spelling variants from
    reporters-db, then the small hand-written alias list.
    """
    norm = _normalize(cite)
    if norm in BY_CITE:
        return BY_CITE[norm]
    key = norm.translate(_SQUASH).lower()
    if key in BY_KEY:
        return BY_KEY[key]
    if key in BY_VARIATION:
        found = BY_CITE.get(BY_VARIATION[key])
        if found is not None:
            return found
    if key in ALIASES:
        return BY_CITE.get(_normalize(ALIASES[key]))
    return None


def is_known(cite: str) -> bool:
    return lookup(cite) is not None


def series_for_year(family: str, year: int) -> Reporter | None:
    """Which series of a reporter family was publishing in ``year``.

    Used to turn "this cannot be F.2d in 2015" into the more useful "did you
    mean F.3d?".
    """
    candidates = [r for r in _TABLE if r.family == family and r.covers_year(year)]
    if not candidates:
        return None
    # Prefer the series whose span most tightly contains the year.
    candidates.sort(key=lambda r: (r.last_year or 9999) - r.first_year)
    return candidates[0]


def all_reporters() -> tuple[Reporter, ...]:
    """Every reporter series in the active table."""
    return _ACTIVE


# --- optional reporters-db bridge ----------------------------------------

def reporters_db_knows(cite: str) -> bool | None:
    """Ask Free Law Project's ``reporters-db`` whether a reporter exists.

    Returns ``None`` when the package is not installed, so callers can fall
    back to the built-in table rather than treating absence as a failure.
    """
    try:
        from reporters_db import EDITIONS, REPORTERS  # type: ignore
    except Exception:
        return None
    norm = _normalize(cite)
    if norm in EDITIONS or norm in REPORTERS:
        return True
    # reporters-db keys are exact; try a squashed comparison as a fallback.
    key = norm.translate(_SQUASH).lower()
    for candidate in list(EDITIONS) + list(REPORTERS):
        if str(candidate).translate(_SQUASH).lower() == key:
            return True
    return False


# ---------------------------------------------------------------------------
# foreign law reports
# ---------------------------------------------------------------------------

#: Common law reports from outside the United States, by squashed
#: abbreviation. A brief may cite them properly, so they are neither unknown
#: reporters nor evidence of fabrication; they are simply outside the US law
#: libraries this tool can look things up in. Only used when the US tables do
#: not already know the abbreviation.
_FOREIGN = {
    "hkc": "Hong Kong Cases",
    "hklr": "Hong Kong Law Reports",
    "hklrd": "Hong Kong Law Reports & Digest",
    "hkcfar": "Hong Kong Court of Final Appeal Reports",
    "nzlr": "New Zealand Law Reports",
    "ac": "Law Reports, Appeal Cases (England and Wales)",
    "qb": "Law Reports, Queen's Bench (England and Wales)",
    "kb": "Law Reports, King's Bench (England and Wales)",
    "ch": "Law Reports, Chancery (England and Wales)",
    "fam": "Law Reports, Family (England and Wales)",
    "wlr": "Weekly Law Reports (England and Wales)",
    "aller": "All England Law Reports",
    "lloydsrep": "Lloyd's Law Reports (England and Wales)",
    "dlr": "Dominion Law Reports (Canada)",
    "ecr": "European Court Reports",
    "ehrr": "European Human Rights Reports",
    "ilr": "International Law Reports",
    "slr": "Singapore Law Reports",
    "slrr": "Singapore Law Reports (Reissue)",
    "nswlr": "New South Wales Law Reports (Australia)",
    "aljr": "Australian Law Journal Reports",
}


#: Things cited with a volume and page that are not US case law at all.
_NOT_CASE_LAW = {
    "unts": "a treaty in the United Nations Treaty Series",
    "ust": "a treaty in United States Treaties and Other International Agreements",
    "tias": "a treaty in the Treaties and Other International Acts Series",
    "ilm": "a document in International Legal Materials",
    "lnts": "a treaty in the League of Nations Treaty Series",
    "supctr": "a Rule of the Supreme Court of the United States",
}
_SECONDARY_RE = re.compile(
    r"\b(?:Dictionary|Dict\.|Encyclopedia|Restatement|Treatise)\b"
    r"|\bL\.\s?(?:Rev|J|Q)\.|\bLaw\s+(?:Review|Journal|Quarterly)\b",
    re.IGNORECASE,
)
_YEAR_FIRST_RE = re.compile(r"([\[(])\s*((?:1[6-9]|20)\d{2})\s*[\])]\s*$")


def outside_coverage(reporter: str, before: str = "") -> str | None:
    """What a volume-and-page citation is, when it is not US case law a US
    library could confirm. None for ordinary US reporters.

    ``before`` is the text just ahead of the volume number. Commonwealth
    courts cite reports with the year first, "[2018] 1 S.C.R. 398" or
    "(2009) 237 CLR 582", which no US reporter does in brackets. California
    style does put a year in parentheses first, so a parenthesized year
    counts only when no US reporter by that name was publishing that year.
    """
    squashed = _normalize(reporter).translate(_SQUASH).lower()
    if squashed in _NOT_CASE_LAW:
        return _NOT_CASE_LAW[squashed]
    if _SECONDARY_RE.search(reporter):
        return "a secondary source (a dictionary, treatise or journal), not a case"
    rep = lookup(reporter)
    if rep is not None and rep.jurisdiction in ("specialty_west", "specialty_lexis"):
        return ("a Westlaw or Lexis database citation, which free case-law "
                "libraries do not index")
    m = _YEAR_FIRST_RE.search(before or "")
    if m:
        year = int(m.group(2))
        if m.group(1) == "[" or rep is None or not rep.covers_year(year):
            return ("a law report from outside the United States (it is cited "
                    "year first, as Commonwealth reports are)")
    foreign = foreign_report(reporter)
    if foreign:
        return f"a law report from outside the United States ({foreign})"
    return None


def foreign_report(cite: str) -> str | None:
    """The name of a non-US law report, or None.

    None also when the US tables know the abbreviation, so a US reporter that
    happens to share letters with a foreign one is never relabeled.
    """
    if is_known(cite):
        return None
    return _FOREIGN.get(_normalize(cite).translate(_SQUASH).lower())

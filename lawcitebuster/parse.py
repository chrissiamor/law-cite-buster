"""Document parsing: citations, quotations, defined terms, cross-references.

Two-pass citation extraction.  The first pass matches an alternation built from
the known-reporter table, which is precise.  The second pass matches a generic
``<volume> <Reporter> <page>`` shape over the text the first pass did not
consume, which is how an unknown or invented reporter gets noticed at all.

If ``eyecite`` is installed its results are merged in and preferred, but
nothing here depends on it.
"""

from __future__ import annotations

import bisect
import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

from . import reporters

# ---------------------------------------------------------------------------
# data model
# ---------------------------------------------------------------------------


@dataclass
class Span:
    start: int
    end: int


@dataclass
class CaseCitation:
    """A citation to a judicial opinion in a volume/reporter/page reporter."""

    raw: str
    volume: int
    reporter: str
    page: int
    span: Span
    line: int = 0
    case_name: str | None = None
    pincite: tuple[int, int] | None = None
    court: str | None = None
    year: int | None = None
    parenthetical: str | None = None
    is_short_form: bool = False
    source: str = "regex"  # or "eyecite"
    #: Set when this is not US case law a US library could confirm (a
    #: foreign report, a treaty, a Westlaw number): what it is, in words.
    outside: str | None = None
    #: Offset where the case name begins, when one was found.
    name_start: int | None = None

    @property
    def cite_start(self) -> int:
        """Start of the whole citation, case name included."""
        return self.name_start if self.name_start is not None else self.span.start

    @property
    def base(self) -> str:
        """Citation without pincite or parenthetical, e.g. ``410 U.S. 113``."""
        return f"{self.volume} {self.reporter} {self.page}"

    @property
    def label(self) -> str:
        """Short human label used as the report subject."""
        if self.case_name:
            return f"{self.case_name}, {self.base}"
        return self.base

    @property
    def pincite_text(self) -> str:
        if not self.pincite:
            return ""
        lo, hi = self.pincite
        return str(lo) if lo == hi else f"{lo}-{hi}"


@dataclass
class StatuteCitation:
    """A citation to a code section (U.S.C., C.F.R., state codes)."""

    raw: str
    code: str
    title: str | None
    section: str
    span: Span
    line: int = 0
    year: int | None = None

    @property
    def cite_start(self) -> int:
        return self.span.start

    @property
    def label(self) -> str:
        return self.raw.strip()


@dataclass
class Quotation:
    """Quoted text and the citation it appears to rest on."""

    text: str
    span: Span
    line: int = 0
    attributed_to: CaseCitation | StatuteCitation | None = None
    word_count: int = 0
    block: bool = False

    @property
    def label(self) -> str:
        preview = " ".join(self.text.split())
        if len(preview) > 60:
            preview = preview[:57] + "..."
        return f'"{preview}"'


@dataclass
class DefinedTerm:
    term: str
    span: Span
    line: int = 0
    pattern: str = ""
    definition: str = ""


@dataclass
class CrossReference:
    raw: str
    kind: str  # section | article | exhibit | schedule | appendix | paragraph | note
    target: str
    span: Span
    line: int = 0


@dataclass
class Anchor:
    """A structural label the document itself defines (a heading, an exhibit)."""

    kind: str
    label: str
    line: int = 0
    text: str = ""
    #: Column where the heading label's match ends, so a reference later on
    #: the same line is not mistaken for the heading itself.
    match_end: int = 0


@dataclass
class Document:
    name: str
    text: str
    lines: list[str] = field(default_factory=list)
    cases: list[CaseCitation] = field(default_factory=list)
    #: Volume-and-page citations outside US case law (see CaseCitation.outside).
    #: Kept apart so checks built on US reporters never judge them.
    outside_cases: list[CaseCitation] = field(default_factory=list)
    statutes: list[StatuteCitation] = field(default_factory=list)
    quotes: list[Quotation] = field(default_factory=list)
    defined_terms: list[DefinedTerm] = field(default_factory=list)
    quoted_candidates: list[DefinedTerm] = field(default_factory=list)
    cross_refs: list[CrossReference] = field(default_factory=list)
    anchors: list[Anchor] = field(default_factory=list)
    date: _dt.date | None = None
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def citations(self) -> list[CaseCitation | StatuteCitation]:
        return [*self.cases, *self.statutes]

    def anchor_labels(self, kind: str) -> set[str]:
        return {a.label for a in self.anchors if a.kind == kind}


# ---------------------------------------------------------------------------
# regex construction
# ---------------------------------------------------------------------------

_DASH = r"[-‐‑‒–—]"
# Single quotes are deliberately excluded: U+2019 doubles as the apostrophe in
# "party's", so including it mis-pairs quotations in any document that uses
# curly punctuation.
_QUOTE_OPEN = "“\""
_QUOTE_CLOSE = "”\""


def _reporter_alternation() -> str:
    """Alternation of known reporters, longest first so ``F. Supp. 2d`` wins."""
    cites = sorted({r.cite for r in reporters.all_reporters()}, key=len, reverse=True)
    parts = []
    for cite in cites:
        # Allow flexible whitespace and optional dots: "F.Supp.2d" == "F. Supp. 2d".
        pattern = re.escape(cite)
        pattern = pattern.replace(r"\ ", r"\s*")
        pattern = pattern.replace(r"\.", r"\.?")
        pattern = pattern.replace("'", r"['’]")
        parts.append(pattern)
    return "|".join(parts)


_PIN = rf"(?:,\s*(?P<pincite>\d+(?:\s*{_DASH}\s*\d+)?))?"
# One level of nesting is allowed so that court designations which carry their
# own parentheses -- "(C.A.9 (Cal.) 2010)" -- still yield a court and a year
# instead of silently dropping both.
_PAREN = r"(?:\s*\((?P<paren>(?:[^()]|\([^()]{0,40}\)){0,80})\))?"

_KNOWN_CITE_RE = re.compile(
    rf"(?P<volume>\d{{1,4}})\s+(?P<reporter>{_reporter_alternation()})\s+(?P<page>\d{{1,5}})"
    rf"{_PIN}{_PAREN}",
    re.UNICODE,
)

# Generic shape, used only on text the precise pass did not consume.
_GENERIC_CITE_RE = re.compile(
    r"(?P<volume>\d{1,4})\s+"
    r"(?P<reporter>[A-Z][A-Za-z]{0,12}\.?(?:\s?[A-Z0-9][A-Za-z]{0,12}\.?){0,3})\s+"
    r"(?P<page>\d{1,5})" + _PIN + _PAREN,
    re.UNICODE,
)

# A party name is a run of capitalized tokens, optionally joined by the small
# set of lowercase particles that really do appear inside case names ("Board
# OF Education", "People EX REL. Smith"), followed by optional corporate
# suffixes that carry their own comma ("Liberty Lobby, Inc.").
_NAME_TOKEN = r"[A-Z][\w.'’&/-]*"
_PARTICLE = r"(?:of|the|and|for|de|del|la|le|van|von|der|den|du|da|dos|ex|rel\.?|et|al\.?|on)"
_CORP_SUFFIX = (
    r"(?:,\s*(?:Inc|Corp|Co|Ltd|LLC|L\.L\.C|LLP|L\.L\.P|L\.P|P\.C|N\.A|S\.A|"
    r"PLC|GmbH|AG|NV|et\s+al)\.?)*"
)
_PARTY = rf"{_NAME_TOKEN}(?:\s+(?:{_NAME_TOKEN}|{_PARTICLE}))*{_CORP_SUFFIX}"

_CASE_NAME_RE = re.compile(
    rf"(?P<name>"
    rf"(?:In re|In Re|Ex parte|Ex Parte|In the Matter of)\s+{_PARTY}"
    rf"|"
    rf"{_PARTY}\s+v\.?\s+{_PARTY}"
    rf")\s*,\s*$",
    re.UNICODE,
)

#: Introductory signals stripped off the front of a matched case name.
#:
#: Two groups. The first are citation signals. The second are ordinary
#: sentence openers that happen to be capitalized at the start of a sentence
#: ("Also Smith v. Jones", "And Roe v. Wade") and so look like a first party
#: to the name pattern. No real party name begins with any of them, and
#: "In re" is matched by its own alternative before this runs, so "in" is
#: deliberately absent from the list.
_SIGNAL_RE = re.compile(
    r"^(?:"
    r"see\s+also|see\s+generally|see|but\s+see|but\s+cf\.?|cf\.?|compare|"
    r"accord|contra|e\.g\.,?|i\.e\.,?|quoting|citing|discussing|following|"
    r"overruled\s+by|abrogated\s+by|aff'd|rev'd|cert\.\s+denied|"
    r"as\s+stated\s+in|relying\s+on|citation\s+omitted"
    r"|"
    r"also|and|but|moreover|further|furthermore|finally|indeed|thus|"
    r"therefore|however|similarly|likewise|again|here|there|then|"
    r"nevertheless|nonetheless|accordingly|instead|rather|although|though|"
    r"because|since|while|whereas|yet|so|for|per"
    r")[\s,]+",
    re.IGNORECASE,
)

_STATUTE_RE = re.compile(
    r"(?:(?P<title>\d+)\s+)?"
    r"(?P<code>U\.?S\.?C\.?A?\.?|C\.?F\.?R\.?|Fed\.\s?R\.\s?(?:Civ|Crim|Evid|App)\.\s?P\.?)"
    r"\s*(?:§{1,2}|[Ss]ec(?:tion|\.)?|[Rr]ule)?\s*"
    # The section must not end on punctuation, or "§ 1983." swallows the
    # sentence's full stop and every label carries a stray dot.
    r"(?P<section>\d+(?:[\w.–—()-]*[\w)])?)",
    re.UNICODE,
)

# Public laws ("Pub. L. No. 111-148", "Pub. L. 104–193") and the Statutes at
# Large ("124 Stat. 119"). Read as statutes so they are looked up as session
# laws, never as court cases with an unknown reporter.
_PUBLIC_LAW_RE = re.compile(
    r"\bPub(?:lic)?\.?\s*L(?:aw|\.)?\s*(?:No\.?\s*)?"
    r"(?P<congress>\d{1,3})\s*[-\u2010-\u2014]\s*(?P<number>\d{1,4})\b"
)
_STATUTES_AT_LARGE_RE = re.compile(r"\b(?P<volume>\d{1,3})\s+Stat\.\s*(?P<page>\d{1,5})\b")

_BARE_SECTION_RE = re.compile(
    r"§{1,2}\s*(?P<section>\d+(?:[\w.()-]*[\w)])?)"
)

_YEAR_RE = re.compile(r"\b(1[6-9]\d{2}|20\d{2}|21\d{2})\b")

# No minimum length here on purpose.  A minimum inside the pattern makes the
# scanner skip the opening delimiter of a short quote and then read that
# quote's *closing* delimiter as an opening one, which shifts the pairing of
# every later quotation in the document.  Length is filtered in Python instead.
_QUOTE_RE = re.compile(
    rf"[{_QUOTE_OPEN}](?P<text>[^{_QUOTE_CLOSE}]{{1,1200}})[{_QUOTE_CLOSE}]",
    re.UNICODE | re.DOTALL,
)

def _looks_like_defined_term(term: str) -> bool:
    """Shape test for an ambiguous parenthetical quote.

    ``(the "Purchase Price")`` is a definition.  ``("conclusory denials cannot
    defeat a well-pleaded complaint")`` is an explanatory parenthetical quoting
    an opinion, and the two are indistinguishable by punctuation alone.  A
    defined term is short and starts with a capital; a quoted passage is
    neither.  Getting this wrong in the permissive direction would silently
    exclude parenthetical quotations from quote verification, which is where
    courts have actually found invented quotes.
    """
    words = term.split()
    if not words or len(words) > 6:
        return False
    return term[:1].isupper()


#: ``(name, pattern, needs_shape_check)``.  "means" and "is defined as" are
#: unambiguous, so only the bare parenthetical needs the shape test.
_DEF_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    (
        "quoted-means",
        re.compile(
            rf"[{_QUOTE_OPEN}](?P<term>[^{_QUOTE_CLOSE}]{{1,60}})[{_QUOTE_CLOSE}]"
            r"\s*(?:\([^)]*\)\s*)?(?:shall\s+)?mean(?:s|ing)?\b(?P<definition>[^.;]{0,200})",
            re.UNICODE,
        ),
        False,
    ),
    (
        "parenthetical-the",
        re.compile(
            rf"\(\s*(?:each\s+|collectively,?\s+|together,?\s+|hereinafter,?\s+)?"
            rf"(?:the|a|an)?\s*[{_QUOTE_OPEN}](?P<term>[^{_QUOTE_CLOSE}]{{1,60}})"
            rf"[{_QUOTE_CLOSE}]\s*\)",
            re.UNICODE,
        ),
        True,
    ),
    (
        "defined-as",
        re.compile(
            rf"[{_QUOTE_OPEN}](?P<term>[^{_QUOTE_CLOSE}]{{1,60}})[{_QUOTE_CLOSE}]"
            r"\s*(?:is|are)\s+defined\s+as\b(?P<definition>[^.;]{0,200})",
            re.UNICODE,
        ),
        False,
    ),
)

_XREF_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("section", re.compile(r"\b[Ss]ections?\s+(?P<target>\d+(?:\.\d+)*(?:\([a-z0-9]+\))*)")),
    ("section", re.compile(r"§{1,2}\s*(?P<target>\d+(?:\.\d+)*(?:\([a-z0-9]+\))*)")),
    ("article", re.compile(r"\b[Aa]rticles?\s+(?P<target>[IVXLC]+|\d+)\b")),
    ("exhibit", re.compile(r"\b[Ee]xhibits?\s+(?P<target>[A-Z0-9]{1,3})\b")),
    ("schedule", re.compile(r"\b[Ss]chedules?\s+(?P<target>[A-Z0-9]{1,3}(?:\.\d+)?)\b")),
    ("appendix", re.compile(r"\b[Aa]ppendix\s+(?P<target>[A-Z0-9]{1,3})\b")),
    ("annex", re.compile(r"\b[Aa]nnex\s+(?P<target>[A-Z0-9]{1,3})\b")),
    ("note", re.compile(r"\bsupra\s+note\s+(?P<target>\d+)\b")),
)

_ANCHOR_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("section", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Section|SECTION|Sec\.)\s+(?P<label>\d+(?:\.\d+)*)")),
    ("section", re.compile(r"^\s*(?:#{1,6}\s*)?(?P<label>\d+(?:\.\d+)+)[.\s]\s*[A-Z“\"]")),
    ("article", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Article|ARTICLE)\s+(?P<label>[IVXLC]+|\d+)\b")),
    ("exhibit", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Exhibit|EXHIBIT)\s+(?P<label>[A-Z0-9]{1,3})\b")),
    ("schedule", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Schedule|SCHEDULE)\s+(?P<label>[A-Z0-9]{1,3}(?:\.\d+)?)\b")),
    ("appendix", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Appendix|APPENDIX)\s+(?P<label>[A-Z0-9]{1,3})\b")),
    ("annex", re.compile(r"^\s*(?:#{1,6}\s*)?(?:Annex|ANNEX)\s+(?P<label>[A-Z0-9]{1,3})\b")),
)

_DATE_RES = (
    re.compile(r"\b(?:Dated?|Date)\s*:?\s*(?P<d>[A-Z][a-z]+\s+\d{1,2},\s*\d{4})"),
    re.compile(r"\b(?:Dated?|Date)\s*:?\s*(?P<d>\d{4}-\d{2}-\d{2})"),
    re.compile(r"\bthis\s+\d{1,2}(?:st|nd|rd|th)\s+day\s+of\s+(?P<d>[A-Z][a-z]+\s+\d{4})"),
)

_SHORT_FORM_RE = re.compile(r"\b(?:id\.|ibid\.|supra|infra)\b", re.IGNORECASE)

#: Words that look like a reporter in the generic pass but are not one.
# Codes and session laws have the volume-word-number shape of a case cite
# ("8 U.S.C. 1252", "124 Stat. 119") but are not cases. Read as cases they
# would be reported as unknown reporters, which is a false accusation, and
# sent to a case-law lookup that cannot find them. The statute pass handles
# the codes it knows.
_CODE_REPORTERS = {"USC", "USCA", "USCS", "CFR", "STAT", "FEDREG", "PUBL", "PUBLNO",
                   "PUBLAW", "PUBLAWNO", "PL"}


def _is_code_reporter(reporter: str) -> bool:
    squashed = reporter.replace(".", "").replace(" ", "").upper()
    return squashed in _CODE_REPORTERS or bool(
        re.search(r"\b(?:Code|Codes|Comp|Laws|Rev|Stat|Ann)\b\.?$", reporter)
        and not reporters.lookup(reporter)
    )


_GENERIC_STOPWORDS = {
    "the", "and", "of", "in", "at", "to", "see", "also", "cf", "but", "no", "nos",
    "note", "notes", "page", "pages", "pp", "p", "para", "paras", "section",
    "sections", "art", "arts", "exhibit", "schedule", "annex", "appendix",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "stat", "percent",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class _LineIndex:
    """Maps character offsets to 1-based line numbers."""

    def __init__(self, text: str) -> None:
        self._starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self._starts.append(i + 1)

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self._starts, offset)


def _parse_pincite(raw: str | None) -> tuple[int, int] | None:
    if not raw:
        return None
    parts = re.split(_DASH, raw)
    try:
        nums = [int(p.strip()) for p in parts if p.strip()]
    except ValueError:
        return None
    if not nums:
        return None
    if len(nums) == 1:
        return (nums[0], nums[0])
    lo, hi = nums[0], nums[-1]
    # "113, 152-56" style short-hand end pages: 152-56 means 152-156.
    if hi < lo:
        hi_s, lo_s = str(hi), str(lo)
        if len(hi_s) < len(lo_s):
            hi = int(lo_s[: len(lo_s) - len(hi_s)] + hi_s)
    return (lo, max(lo, hi))


def _split_parenthetical(paren: str | None) -> tuple[str | None, int | None]:
    """Split ``(9th Cir. 2015)`` into court and year."""
    if not paren:
        return None, None
    years = _YEAR_RE.findall(paren)
    year = int(years[-1]) if years else None
    court = paren
    if years:
        court = _YEAR_RE.sub("", paren)
    court = court.strip(" ,;")
    return (court or None), year


def _find_case_name(
    text: str, cite_start: int, window: int = 220
) -> tuple[str | None, int | None]:
    """Look back from a citation for a case name ending in a comma."""
    lo = max(0, cite_start - window)
    prefix = text[lo:cite_start]
    # Never cross a blank line: a case name does not span paragraphs.
    prefix = re.split(r"\n\s*\n", prefix)[-1]
    prefix = prefix.lstrip(" \t([")

    # The pattern is anchored to the end of the prefix, so the leftmost match
    # is the longest name ending just before the citation.  The particle rule
    # in _PARTY is what stops it from swallowing the preceding sentence.
    m = _CASE_NAME_RE.search(prefix)
    if not m:
        return None, None

    # Absolute offset where the case name begins, so a quotation can be
    # attributed to "Smith v. Jones, 1 U.S. 1" rather than to the bare volume.
    name_start = lo + (len(text[lo:cite_start]) - len(prefix)) + m.start("name")
    name = " ".join(m.group("name").split()).strip(" ,")
    # Signals ("See also", "Compare") can be capitalized and so look like a
    # first party; strip them, repeatedly, after matching.
    while True:
        stripped = _SIGNAL_RE.sub("", name).strip(" ,")
        if stripped == name:
            break
        name_start += len(name) - len(stripped)
        name = stripped
    # A name that lost its left party to signal-stripping is not usable.
    if name.startswith("v.") or name.startswith("v "):
        return None, None
    if not name:
        return None, None
    return name, name_start


def _name_kwargs(text: str, cite_start: int) -> dict[str, Any]:
    name, name_start = _find_case_name(text, cite_start)
    return {"case_name": name, "name_start": name_start}


def _overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in taken)


# ---------------------------------------------------------------------------
# citation extraction
# ---------------------------------------------------------------------------


def _extract_known(text: str, index: _LineIndex, taken: list[tuple[int, int]]) -> list[CaseCitation]:
    out: list[CaseCitation] = []
    for m in _KNOWN_CITE_RE.finditer(text):
        span = (m.start(), m.end())
        if _overlaps(span, taken):
            continue
        reporter_raw = " ".join(m.group("reporter").split())
        if _is_code_reporter(reporter_raw):
            continue
        rep = reporters.lookup(reporter_raw)
        court, year = _split_parenthetical(m.group("paren"))
        out.append(
            CaseCitation(
                raw=m.group(0).strip(),
                volume=int(m.group("volume")),
                reporter=rep.cite if rep else reporter_raw,
                page=int(m.group("page")),
                span=Span(*span),
                line=index.line_of(m.start()),
                pincite=_parse_pincite(m.group("pincite")),
                court=court,
                year=year,
                parenthetical=m.group("paren"),
                **_name_kwargs(text, m.start()),
            )
        )
        taken.append(span)
    return out


def _extract_generic(text: str, index: _LineIndex, taken: list[tuple[int, int]]) -> list[CaseCitation]:
    out: list[CaseCitation] = []
    for m in _GENERIC_CITE_RE.finditer(text):
        span = (m.start(), m.end())
        if _overlaps(span, taken):
            continue
        reporter_raw = " ".join(m.group("reporter").split())
        first = reporter_raw.split()[0].strip(".").lower()
        if first in _GENERIC_STOPWORDS:
            continue
        if _is_code_reporter(reporter_raw):
            continue
        if len(reporter_raw.replace(".", "").replace(" ", "")) < 2:
            continue
        court, year = _split_parenthetical(m.group("paren"))
        out.append(
            CaseCitation(
                raw=m.group(0).strip(),
                volume=int(m.group("volume")),
                reporter=reporter_raw,
                page=int(m.group("page")),
                span=Span(*span),
                line=index.line_of(m.start()),
                pincite=_parse_pincite(m.group("pincite")),
                court=court,
                year=year,
                parenthetical=m.group("paren"),
                **_name_kwargs(text, m.start()),
            )
        )
        taken.append(span)
    return out


def _extract_eyecite(
    text: str, index: _LineIndex, taken: list[tuple[int, int]]
) -> list[CaseCitation]:
    """Add citations eyecite finds that the regex passes missed.

    Strictly a gap-filler, and ordered last on purpose. An earlier version ran
    eyecite first and let it claim spans; CI caught the consequence, which is
    worth recording because it is the exact failure mode of code written
    against a documented API and never executed.

    eyecite reports a court as its own identifier ("ca9"), not as the
    parenthetical as written ("9th Cir."), and does not hand back the
    parenthetical at all. So citations it claimed arrived with no usable
    court, the regex pass never saw them because their spans were taken, and
    every court check silently degraded from FAIL to PASS -- a checker
    reporting bad citations as fine, which is the worst direction to fail in.

    Now the tested regex passes run first and keep their complete data, and
    whatever eyecite adds is re-read from the surrounding text with the same
    helpers, so a citation from either source carries the same fields.
    """
    try:  # pragma: no cover - depends on optional dependency
        from eyecite import get_citations  # type: ignore
        from eyecite.models import FullCaseCitation  # type: ignore
    except Exception:
        return []

    out: list[CaseCitation] = []
    try:  # pragma: no cover
        found = get_citations(text)
    except Exception:
        return []

    for c in found:  # pragma: no cover
        if not isinstance(c, FullCaseCitation):
            continue
        g = dict(getattr(c, "groups", {}) or {})
        try:
            volume = int(g.get("volume"))
            page = int(re.sub(r"\D", "", str(g.get("page"))))
        except (TypeError, ValueError):
            continue

        # A span we cannot locate is useless: without it we cannot tell
        # whether the regex passes already found this citation, nor read the
        # parenthetical that follows it. Skip rather than guess at offset 0,
        # which would claim the head of the document.
        span = getattr(c, "span", None)
        try:
            start, end = span() if callable(span) else span
            start, end = int(start), int(end)
        except Exception:
            continue
        if end <= start or end > len(text):
            continue
        if _overlaps((start, end), taken):
            continue  # the regex passes already have this one

        # Re-read the parenthetical from the text, so court and year match
        # what the document actually says.
        tail = text[end : end + 120]
        m = re.match(r"\s*,?\s*(?P<pincite>\d+(?:\s*[-\u2013]\s*\d+)?)?\s*" + _PAREN, tail)
        court = year = None
        pincite = None
        if m:
            court, year = _split_parenthetical(m.group("paren"))
            pincite = _parse_pincite(m.group("pincite"))

        out.append(
            CaseCitation(
                raw=text[start:end],
                volume=volume,
                reporter=" ".join(str(g.get("reporter") or "").split()),
                page=page,
                span=Span(start, end),
                line=index.line_of(start),
                pincite=pincite,
                court=court,
                year=year,
                source="eyecite",
                **_name_kwargs(text, start),
            )
        )
        taken.append((start, end))
    return out


def _extract_statutes(text: str, index: _LineIndex) -> list[StatuteCitation]:
    out: list[StatuteCitation] = []
    taken: list[tuple[int, int]] = []
    for m in _STATUTE_RE.finditer(text):
        span = (m.start(), m.end())
        code = re.sub(r"\s+", " ", m.group("code")).strip()
        # Normalize the common codes.
        squashed = code.replace(".", "").replace(" ", "").upper()
        if squashed.startswith("USCA"):
            code = "U.S.C.A."
        elif squashed.startswith("USC"):
            code = "U.S.C."
        elif squashed.startswith("CFR"):
            code = "C.F.R."
        out.append(
            StatuteCitation(
                raw=m.group(0).strip(),
                code=code,
                title=m.group("title"),
                section=m.group("section").strip(" .,"),
                span=Span(*span),
                line=index.line_of(m.start()),
            )
        )
        taken.append(span)
    for m in _PUBLIC_LAW_RE.finditer(text):
        span = (m.start(), m.end())
        if _overlaps(span, taken):
            continue
        out.append(
            StatuteCitation(
                raw=f"Pub. L. No. {m.group('congress')}-{m.group('number')}",
                code="Pub. L.",
                title=m.group("congress"),
                section=m.group("number"),
                span=Span(*span),
                line=index.line_of(m.start()),
            )
        )
        taken.append(span)
    for m in _STATUTES_AT_LARGE_RE.finditer(text):
        span = (m.start(), m.end())
        if _overlaps(span, taken):
            continue
        out.append(
            StatuteCitation(
                raw=f"{m.group('volume')} Stat. {m.group('page')}",
                code="Stat.",
                title=m.group("volume"),
                section=m.group("page"),
                span=Span(*span),
                line=index.line_of(m.start()),
            )
        )
        taken.append(span)
    for m in _BARE_SECTION_RE.finditer(text):
        span = (m.start(), m.end())
        if _overlaps(span, taken):
            continue
        out.append(
            StatuteCitation(
                raw=m.group(0).strip(),
                code="§",
                title=None,
                section=m.group("section").strip(" .,"),
                span=Span(*span),
                line=index.line_of(m.start()),
            )
        )
    return out


# ---------------------------------------------------------------------------
# quotations, definitions, cross-references
# ---------------------------------------------------------------------------


_SENTENCE_END_RE = re.compile(r"[.;:!?](?:\s|$)|\n\s*\n")


#: Introductory signals that mark a citation as *not* the source of a direct
#: quotation. Under Bluebook rule 1.2 the source of a direct quote takes no
#: signal; "see", "cf.", "accord" and the rest introduce authority that
#: supports, compares or agrees, never the words quoted. Narrower than
#: _SIGNAL_RE on purpose: "quoting", "citing" and plain connectives are not here.
_NOT_SOURCE_SIGNAL_RE = re.compile(
    r"^[\s\"\'\u201c\u201d\u2018\u2019.,;:)\]]*"
    r"(?:see(?:\s+also|\s+generally)?|but\s+see|but\s+cf\.?|cf\.?|compare|accord|contra)"
    r"(?:\s|,|$)",
    re.IGNORECASE,
)


def _same_clause(text: str, start: int, end: int) -> bool:
    """Whether two offsets sit in one clause, with no sentence break between.

    Used to recognize ``under 15 U.S.C. § 8888, which requires notice "..."``,
    where the source is the citation the quote hangs off grammatically rather
    than the next citation to appear.  A sentence boundary in between means
    the quote has started a new thought and its citation is yet to come.
    """
    if end <= start:
        return True
    between = text[start:end]
    # A citation's own trailing period ("(1986).") ends the sentence, so a
    # quote after it belongs to whatever comes next.
    return _SENTENCE_END_RE.search(between) is None


def _nearest_citation(
    offset: int,
    end: int,
    cites: list[CaseCitation | StatuteCitation],
    window: int = 300,
    text: str = "",
) -> CaseCitation | StatuteCitation | None:
    """Citation a quotation is most likely resting on.

    Legal convention puts the supporting citation *after* the quotation, so a
    following citation always wins over a preceding one, however much closer
    the preceding one happens to be.  The one exception is the explanatory
    parenthetical -- ``Smith v. Jones, 1 U.S. 1, 5 (1999) ("the rule is X")``
    -- where the quote sits immediately after its own citation; that is
    recognized by adjacency, within a few characters.

    Distances are measured to :attr:`cite_start`, which includes the case
    name, so a quote followed by ``Anderson v. Liberty Lobby, Inc., 477 U.S.
    242`` is attributed to Anderson rather than to whatever was cited before.
    """
    forward: tuple[int, Any] | None = None
    backward: tuple[int, Any] | None = None

    for c in cites:
        start = c.cite_start
        if start >= end:
            cost = start - end
            if cost <= window and (forward is None or cost < forward[0]):
                forward = (cost, c)
        elif c.span.end <= offset:
            cost = offset - c.span.end
            if cost <= window and (backward is None or cost < backward[0]):
                backward = (cost, c)

    # A preceding citation wins only when the quote belongs to it
    # grammatically: an explanatory parenthetical hanging off the citation, or
    # a relative clause in the same sentence. Otherwise the following citation
    # is the source, per the usual convention.
    backward_eligible = False
    if backward is not None:
        adjacent = backward[0] <= 4
        backward_eligible = adjacent or (
            bool(text) and _same_clause(text, backward[1].span.end, offset)
        )

    if backward_eligible and forward is not None:
        # A following citation introduced by a signal ("See also 21 C.F.R.
        # 101.9") is additional authority, not the quote's source, so the
        # citation the quote hangs off grammatically keeps it however close
        # the signalled one sits. Only this tie is affected: with no eligible
        # preceding citation the following one still wins, signal or not.
        if text and _NOT_SOURCE_SIGNAL_RE.match(text[end:forward[1].cite_start]):
            return backward[1]
        # Both plausible: take the closer, with the tie going forward.
        return backward[1] if backward[0] < forward[0] else forward[1]
    if backward_eligible:
        return backward[1]
    if forward is not None:
        return forward[1]
    return backward[1] if backward is not None else None


def _extract_quotes(
    text: str,
    index: _LineIndex,
    cites: list[CaseCitation | StatuteCitation],
    min_words: int = 4,
) -> list[Quotation]:
    out: list[Quotation] = []
    defined_spans = []  # quotes that are really defined terms, skipped below
    for _name, pattern, needs_shape in _DEF_PATTERNS:
        for m in pattern.finditer(text):
            term = " ".join(m.group("term").split()).strip(" ,.;")
            if needs_shape and not _looks_like_defined_term(term):
                continue
            defined_spans.append((m.start(), m.end()))

    for m in _QUOTE_RE.finditer(text):
        body = m.group("text")
        words = body.split()
        if len(words) < min_words:
            continue
        if _overlaps((m.start(), m.end()), defined_spans):
            continue
        out.append(
            Quotation(
                text=body,
                span=Span(m.start(), m.end()),
                line=index.line_of(m.start()),
                attributed_to=_nearest_citation(m.start(), m.end(), cites, text=text),
                word_count=len(words),
            )
        )

    # Markdown-style block quotes.
    offset = 0
    for raw_line in text.split("\n"):
        stripped = raw_line.lstrip()
        if stripped.startswith(">"):
            body = stripped.lstrip("> ").strip()
            if len(body.split()) >= min_words:
                start = offset + (len(raw_line) - len(stripped))
                out.append(
                    Quotation(
                        text=body,
                        span=Span(start, start + len(body)),
                        line=index.line_of(start),
                        attributed_to=_nearest_citation(
                            start, start + len(body), cites, text=text
                        ),
                        word_count=len(body.split()),
                        block=True,
                    )
                )
        offset += len(raw_line) + 1
    out.sort(key=lambda q: q.span.start)
    return out


def _extract_definitions(text: str, index: _LineIndex) -> tuple[list[DefinedTerm], list[DefinedTerm]]:
    """Return (defined terms, quoted capitalized phrases that may be terms)."""
    defined: dict[str, DefinedTerm] = {}
    order: list[DefinedTerm] = []
    for pattern_name, pattern, needs_shape in _DEF_PATTERNS:
        for m in pattern.finditer(text):
            term = " ".join(m.group("term").split()).strip(" ,.;")
            if not term or len(term) > 60:
                continue
            if not re.search(r"[A-Za-z]", term):
                continue
            if needs_shape and not _looks_like_defined_term(term):
                continue
            dt = DefinedTerm(
                term=term,
                span=Span(m.start(), m.end()),
                line=index.line_of(m.start()),
                pattern=pattern_name,
                definition=" ".join((m.groupdict().get("definition") or "").split())[:200],
            )
            order.append(dt)
            defined.setdefault(term.lower(), dt)

    # Quoted phrases that look like terms of art but are never defined.
    candidates: list[DefinedTerm] = []
    for m in _QUOTE_RE.finditer(text):
        phrase = " ".join(m.group("text").split()).strip(" ,.;")
        words = phrase.split()
        if not (1 <= len(words) <= 5):
            continue
        if not all(w[:1].isupper() or not w[:1].isalpha() for w in words):
            continue
        if phrase.lower() in defined:
            continue
        candidates.append(
            DefinedTerm(
                term=phrase,
                span=Span(m.start(), m.end()),
                line=index.line_of(m.start()),
                pattern="quoted-candidate",
            )
        )
    return order, candidates


def _extract_cross_refs(
    text: str,
    index: _LineIndex,
    reserved: list[tuple[int, int]] | None = None,
) -> list[CrossReference]:
    """Find internal cross-references.

    ``reserved`` holds spans already claimed by citations.  Without it, every
    ``42 U.S.C. § 1983`` would also be read as a reference to "section 1983"
    of the document itself, and the cross-reference check would report a
    document full of dangling references to its own nonexistent sections.
    """
    out: list[CrossReference] = []
    taken: list[tuple[int, int]] = list(reserved or [])
    for kind, pattern in _XREF_RES:
        for m in pattern.finditer(text):
            span = (m.start(), m.end())
            if _overlaps(span, taken):
                continue
            out.append(
                CrossReference(
                    raw=m.group(0).strip(),
                    kind=kind,
                    target=m.group("target").strip(),
                    span=Span(*span),
                    line=index.line_of(m.start()),
                )
            )
            taken.append(span)
    out.sort(key=lambda x: x.span.start)
    return out


def _extract_anchors(lines: list[str]) -> list[Anchor]:
    out: list[Anchor] = []
    for i, line in enumerate(lines, start=1):
        for kind, pattern in _ANCHOR_RES:
            m = pattern.match(line)
            if m:
                out.append(
                    Anchor(
                        kind=kind,
                        label=m.group("label").strip(),
                        line=i,
                        text=line.strip(),
                        match_end=m.end(),
                    )
                )
                break
    return out


def _extract_date(text: str) -> _dt.date | None:
    for pattern in _DATE_RES:
        m = pattern.search(text)
        if not m:
            continue
        raw = " ".join(m.group("d").split())
        for fmt in ("%B %d, %Y", "%Y-%m-%d", "%B %Y"):
            try:
                return _dt.datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
    return None


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def parse_document(
    text: str,
    name: str = "<document>",
    use_eyecite: bool = True,
    min_quote_words: int = 4,
) -> Document:
    """Parse raw document text into a :class:`Document`."""
    index = _LineIndex(text)
    lines = text.split("\n")

    cases: list[CaseCitation] = []
    taken: list[tuple[int, int]] = []

    # Order matters. The regex passes are tested and produce complete
    # records; eyecite runs last and only fills gaps, so it can add recall but
    # can never take a field away from a citation the regex already parsed.
    cases.extend(_extract_known(text, index, taken))
    cases.extend(_extract_generic(text, index, taken))
    if use_eyecite:
        cases.extend(_extract_eyecite(text, index, taken))
    cases.sort(key=lambda c: c.span.start)

    statutes = _extract_statutes(text, index)
    all_cites: list[CaseCitation | StatuteCitation] = [*cases, *statutes]

    quotes = _extract_quotes(text, index, all_cites, min_words=min_quote_words)

    # Quotations are attributed first, so a quote from a foreign case stays
    # tied to it; only then are such citations set apart.
    from . import reporters as _reporters

    outside_cases: list[CaseCitation] = []
    for c in cases:
        at = text.find(f"{c.volume} ", c.span.start, c.span.end + 1)
        at = c.span.start if at < 0 else at
        c.outside = _reporters.outside_coverage(c.reporter, text[max(0, at - 14):at])
    outside_cases = [c for c in cases if c.outside]
    cases = [c for c in cases if not c.outside]
    defined, candidates = _extract_definitions(text, index)
    anchors = _extract_anchors(lines)

    reserved = [(c.span.start, c.span.end) for c in all_cites]
    cross_refs = _extract_cross_refs(text, index, reserved=reserved)
    # A heading ("Section 4.2 Payment") is a label, not a reference to itself.
    # Only the heading's own match is excluded: a real reference further along
    # the same line ("2.1 See Section 1.1") must still be picked up.
    line_starts: dict[int, int] = {}
    offset = 0
    for i, raw_line in enumerate(lines, start=1):
        line_starts[i] = offset
        offset += len(raw_line) + 1
    heading_end = {a.line: a.match_end for a in anchors}
    cross_refs = [
        ref
        for ref in cross_refs
        if ref.span.start - line_starts.get(ref.line, 0) >= heading_end.get(ref.line, 0)
    ]

    doc = Document(
        name=name,
        text=text,
        lines=lines,
        cases=cases,
        outside_cases=outside_cases,
        statutes=statutes,
        quotes=quotes,
        defined_terms=defined,
        quoted_candidates=candidates,
        cross_refs=cross_refs,
        anchors=anchors,
        date=_extract_date(text),
    )
    doc.stats = {
        "characters": len(text),
        "lines": len(lines),
        "case_citations": len(cases),
        "outside_citations": len(outside_cases),
        "statute_citations": len(statutes),
        "quotations": len(quotes),
        "defined_terms": len({d.term.lower() for d in defined}),
        "cross_references": len(cross_refs),
        "short_form_citations": len(_SHORT_FORM_RE.findall(text)),
        "parser": "eyecite+regex" if any(c.source == "eyecite" for c in cases) else "regex",
    }
    return doc


def parse_file(path: str, **kwargs: Any) -> Document:
    """Parse a file.  ``.docx`` and ``.pdf`` are extracted if possible."""
    from .extract import read_text

    text, label = read_text(path)
    kwargs.setdefault("name", label)
    return parse_document(text, **kwargs)


def iter_citation_strings(doc: Document) -> Iterator[str]:
    for c in doc.cases:
        yield c.base
    for s in doc.statutes:
        yield s.label

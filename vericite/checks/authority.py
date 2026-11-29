"""Checks that require a law library.

These are the checks that answer the question a format checker cannot: does
this authority exist, and does it say what the document says it says?

Each lookup is memoized per run so that six checks over one citation cost one
library call.
"""

from __future__ import annotations

from typing import Any, Iterator

from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..parse import CaseCitation, Document, StatuteCitation
from ..providers import LookupResult, LookupStatus
from ..textutil import case_names_match


def _memo(ctx: CheckContext) -> dict[str, LookupResult]:
    store = ctx.config.setdefault("_lookups", {})
    return store


def lookup_case(ctx: CheckContext, cite: CaseCitation) -> LookupResult:
    memo = _memo(ctx)
    key = f"case:{cite.base}"
    if key not in memo:
        memo[key] = ctx.library.lookup_case(cite.volume, cite.reporter, cite.page)
    return memo[key]


def lookup_statute(ctx: CheckContext, cite: StatuteCitation) -> LookupResult:
    memo = _memo(ctx)
    key = f"statute:{cite.code}|{cite.title}|{cite.section}"
    if key not in memo:
        memo[key] = ctx.library.lookup_statute(cite.code, cite.title, cite.section)
    return memo[key]


def _loc(cite: Any) -> Location:
    return Location(line=cite.line, span=(cite.span.start, cite.span.end))


# ---------------------------------------------------------------------------


def check_authority_exists(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does the cited authority exist in the law library?"""
    for cite in doc.cases:
        result = lookup_case(ctx, cite)
        if result.status is LookupStatus.FOUND:
            a = result.authority
            yield Finding(
                check="authority_exists",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Found in {result.provider}: {a.case_name or a.cite}.",
                location=_loc(cite),
                evidence={"case_name": a.case_name, "url": a.url, "year": a.year},
            )
        elif result.status is LookupStatus.NOT_FOUND:
            yield Finding(
                check="authority_exists",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"No such authority in {result.provider}, which is "
                    f"comprehensive for this kind of citation. {result.detail}"
                ).strip(),
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"provider": result.provider, "detail": result.detail},
                suggestion=(
                    "Do not rely on this citation until it is confirmed from the "
                    "reporter itself. A citation absent from a comprehensive "
                    "library is most often fabricated or badly garbled."
                ),
            )
        else:
            yield Finding(
                check="authority_exists",
                outcome=Outcome.SKIP,
                subject=cite.label,
                message=f"Not verified: {result.detail or 'library unavailable'}.",
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"detail": result.detail},
            )

    for statute in doc.statutes:
        if statute.code == "§":
            continue  # a bare section number is not independently checkable
        result = lookup_statute(ctx, statute)
        if result.status is LookupStatus.FOUND:
            yield Finding(
                check="authority_exists",
                outcome=Outcome.PASS,
                subject=statute.label,
                message=f"Found in {result.provider}.",
                location=_loc(statute),
                evidence={"url": result.authority.url if result.authority else None},
            )
        elif result.status is LookupStatus.NOT_FOUND:
            yield Finding(
                check="authority_exists",
                outcome=Outcome.FAIL,
                subject=statute.label,
                message=f"No such provision in {result.provider}. {result.detail}".strip(),
                severity=Severity.CRITICAL,
                location=_loc(statute),
            )
        else:
            yield Finding(
                check="authority_exists",
                outcome=Outcome.SKIP,
                subject=statute.label,
                message=f"Not verified: {result.detail or 'library unavailable'}.",
                severity=Severity.CRITICAL,
                location=_loc(statute),
            )


def check_case_name_matches(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the case name the document gives the name of the case at that cite?

    This is the check that catches the most dangerous failure mode, because the
    citation resolves and so looks verified: a real reporter page, a real case,
    and the wrong case name attached to it.
    """
    threshold = float(ctx.opt("name_threshold", 0.82))
    for cite in doc.cases:
        if not cite.case_name:
            continue
        result = lookup_case(ctx, cite)
        if not result.found or not result.authority:
            continue
        actual = result.authority.case_name
        if not actual:
            yield Finding(
                check="case_name_matches",
                outcome=Outcome.SKIP,
                subject=cite.label,
                message="Library has no case name to compare against.",
                location=_loc(cite),
            )
            continue
        matched, score = case_names_match(cite.case_name, actual, threshold=threshold)
        if matched:
            yield Finding(
                check="case_name_matches",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Case name agrees with the library (similarity {score}).",
                location=_loc(cite),
                evidence={"document": cite.case_name, "library": actual, "score": score},
            )
        else:
            yield Finding(
                check="case_name_matches",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"{cite.base} is {actual!r} in {result.provider}, not "
                    f"{cite.case_name!r}."
                ),
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"document": cite.case_name, "library": actual, "score": score},
                suggestion=(
                    "The citation resolves but to a different case. Either the "
                    "name or the citation was transplanted from somewhere else."
                ),
            )


def check_year_matches(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does the year in the parenthetical match the decision date?"""
    tolerance = int(ctx.opt("year_tolerance", 1))
    for cite in doc.cases:
        if cite.year is None:
            continue
        result = lookup_case(ctx, cite)
        if not result.found or not result.authority or result.authority.year is None:
            continue
        actual = result.authority.year
        delta = abs(actual - cite.year)
        if delta == 0:
            yield Finding(
                check="year_matches",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Year {cite.year} matches the library.",
                location=_loc(cite),
            )
        elif delta <= tolerance:
            yield Finding(
                check="year_matches",
                outcome=Outcome.WARN,
                subject=cite.label,
                message=(
                    f"Year {cite.year} is off by {delta} from the library's "
                    f"{actual} (decision and publication years can differ)."
                ),
                severity=Severity.MINOR,
                location=_loc(cite),
                evidence={"document": cite.year, "library": actual},
            )
        else:
            yield Finding(
                check="year_matches",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=f"Year {cite.year} does not match the library's {actual}.",
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={"document": cite.year, "library": actual},
            )


def check_court_matches(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does the court in the parenthetical match the deciding court?"""
    for cite in doc.cases:
        if not cite.court:
            continue
        result = lookup_case(ctx, cite)
        if not result.found or not result.authority or not result.authority.court:
            continue
        actual = result.authority.court
        doc_court = cite.court.lower().replace(".", "").replace(" ", "")
        lib_court = actual.lower().replace(".", "").replace(" ", "")
        tokens = [t for t in doc_court.replace("cir", " cir ").split() if t]
        hit = doc_court in lib_court or lib_court in doc_court
        if not hit:
            # Compare digit-and-keyword shape: "9thcir" vs "court of appeals
            # for the ninth circuit".
            import re as _re

            ordinal = _re.search(r"(\d+)(?:st|nd|rd|th)", doc_court)
            words = {
                "1": "first", "2": "second", "3": "third", "4": "fourth",
                "5": "fifth", "6": "sixth", "7": "seventh", "8": "eighth",
                "9": "ninth", "10": "tenth", "11": "eleventh",
            }
            if ordinal and words.get(ordinal.group(1), "") in lib_court:
                hit = True
            elif "cir" in doc_court and "appeals" in lib_court:
                hit = ordinal is None
            elif "us" in doc_court and "supreme" in lib_court:
                hit = True

        if hit:
            yield Finding(
                check="court_matches",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Court agrees with the library ({actual}).",
                location=_loc(cite),
            )
        else:
            yield Finding(
                check="court_matches",
                outcome=Outcome.WARN,
                subject=cite.label,
                message=(
                    f"Parenthetical says {cite.court!r}; the library says "
                    f"{actual!r}."
                ),
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={"document": cite.court, "library": actual},
            )


def check_pincite_in_range(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does the pincite fall inside the opinion's actual page range?"""
    for cite in doc.cases:
        if not cite.pincite:
            continue
        result = lookup_case(ctx, cite)
        if not result.found or not result.authority:
            continue
        authority = result.authority
        lo, hi = cite.pincite
        verdict = authority.covers_page(hi)
        if verdict is None:
            yield Finding(
                check="pincite_in_range",
                outcome=Outcome.SKIP,
                subject=cite.label,
                message="Library does not report the opinion's page range.",
                location=_loc(cite),
            )
        elif verdict:
            yield Finding(
                check="pincite_in_range",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=(
                    f"Pincite {cite.pincite_text} is within pages "
                    f"{authority.first_page}-{authority.last_page}."
                ),
                location=_loc(cite),
            )
        else:
            yield Finding(
                check="pincite_in_range",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"Pincite {cite.pincite_text} is outside the opinion, which "
                    f"runs from page {authority.first_page} to "
                    f"{authority.last_page}."
                ),
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={
                    "pincite": list(cite.pincite),
                    "first_page": authority.first_page,
                    "last_page": authority.last_page,
                },
            )


def check_negative_treatment(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Has the authority been overruled, abrogated or superseded?

    This check reports ``SKIP`` unless a provider actually tracks subsequent
    treatment.  Most free backends do not.  Reporting "no negative treatment"
    from a source that does not record negative treatment would be a false
    assurance on exactly the question a lawyer most needs answered, so the
    absence of data is reported as absence of data.
    """
    for cite in doc.cases:
        result = lookup_case(ctx, cite)
        if not result.found or not result.authority:
            continue
        authority = result.authority
        tracks = (
            authority.tracks_treatment
            or bool(authority.raw.get("tracks_treatment"))
            or bool(authority.treatment)
        )
        if not tracks:
            yield Finding(
                check="negative_treatment",
                outcome=Outcome.SKIP,
                subject=cite.label,
                message=(
                    f"Subsequent treatment not checked: {result.provider} does "
                    "not report whether this authority is still good law."
                ),
                severity=Severity.CRITICAL,
                location=_loc(cite),
                suggestion=(
                    "Run this citation through a citator (Shepard's, KeyCite, "
                    "Bcite) before relying on it."
                ),
            )
        elif authority.treatment:
            yield Finding(
                check="negative_treatment",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message="Negative treatment on record: " + "; ".join(authority.treatment),
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"treatment": authority.treatment},
            )
        else:
            yield Finding(
                check="negative_treatment",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"No negative treatment recorded in {result.provider}.",
                location=_loc(cite),
            )


CHECKS: tuple[Check, ...] = (
    Check(
        name="authority_exists",
        description="Cited authority exists in the law library",
        fn=check_authority_exists,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="authority",
    ),
    Check(
        name="case_name_matches",
        description="Case name matches the authority at that citation",
        fn=check_case_name_matches,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="authority",
    ),
    Check(
        name="year_matches",
        description="Year in the parenthetical matches the decision date",
        fn=check_year_matches,
        needs_library=True,
        group="authority",
    ),
    Check(
        name="court_matches",
        description="Court in the parenthetical matches the deciding court",
        fn=check_court_matches,
        needs_library=True,
        group="authority",
    ),
    Check(
        name="pincite_in_range",
        description="Pincite falls inside the opinion's page range",
        fn=check_pincite_in_range,
        needs_library=True,
        group="authority",
    ),
    Check(
        name="negative_treatment",
        description="Authority has not been overruled or superseded",
        fn=check_negative_treatment,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="authority",
    ),
)

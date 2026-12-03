"""Offline citation checks.

Everything here runs with no network and no law library.  These are the
analogue of PoseBusters' geometry checks: they cannot tell you the citation is
*real*, only that its internal structure is possible.  They are worth running
first because they are free, deterministic, and catch a surprising share of
fabricated citations on their own -- an invented cite often lands in a reporter
series that was not being published in the year given.
"""

from __future__ import annotations

import datetime as _dt
import re
from collections import defaultdict
from typing import Iterator

from .. import reporters
from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..parse import CaseCitation, Document
from ..textutil import case_names_match, normalize_case_name

_CIRCUIT_RE = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)\s*Cir\.?|D\.?\s?C\.?\s*Cir\.?|Fed\.?\s*Cir\.?|"
    r"Cir\.?)",
    re.IGNORECASE,
)
_DISTRICT_RE = re.compile(
    r"\b(?:[NSEWMC]\.?\s?D\.?|D\.?)\s*(?:[A-Z][a-z]*\.?|[A-Z]{2,4}\.?)", re.UNICODE
)
_SCOTUS_RE = re.compile(r"\b(?:U\.?\s?S\.?|S\.?\s?Ct\.?|Supreme\s+Court)\b", re.IGNORECASE)
_BAP_RE = re.compile(r"\b(?:B\.?A\.?P\.?|Bankr\.?)\b", re.IGNORECASE)

_SCOTUS_REPORTERS = {"U.S.", "S. Ct.", "L. Ed.", "L. Ed. 2d"}
_CIRCUIT_REPORTERS = {"F.", "F.2d", "F.3d", "F.4th", "F. App'x"}
_DISTRICT_REPORTERS = {"F. Supp.", "F. Supp. 2d", "F. Supp. 3d", "F.R.D."}

#: Before 1932 the Federal Reporter carried district court opinions too, so the
#: court/reporter check must not fire on early volumes.
_F_SERIES_DISTRICT_CUTOFF = 1932


def _loc(cite: CaseCitation) -> Location:
    return Location(line=cite.line, span=(cite.span.start, cite.span.end))


# ---------------------------------------------------------------------------
# individual checks
# ---------------------------------------------------------------------------


def check_reporter_known(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the reporter abbreviation one that exists?"""
    for cite in doc.cases:
        via_db = reporters.reporters_db_knows(cite.reporter)
        known = via_db if via_db is not None else reporters.is_known(cite.reporter)
        source = "reporters-db" if via_db is not None else "built-in table"
        foreign = None if known else reporters.foreign_report(cite.reporter)
        if foreign:
            yield Finding(
                check="reporter_known",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Reporter {cite.reporter!r} recognized as a foreign law report ({foreign}).",
                location=_loc(cite),
            )
        elif known:
            yield Finding(
                check="reporter_known",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Reporter {cite.reporter!r} recognized ({source}).",
                location=_loc(cite),
            )
        else:
            yield Finding(
                check="reporter_known",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"Reporter {cite.reporter!r} is not a recognized reporter "
                    f"abbreviation ({source})."
                ),
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"reporter": cite.reporter, "checked_against": source},
                suggestion=(
                    "Confirm the abbreviation against a citation guide. An "
                    "unrecognized reporter is a common signature of a "
                    "fabricated citation."
                ),
            )


def check_volume_plausible(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the volume number inside the range the reporter has published?"""
    for cite in doc.cases:
        rep = reporters.lookup(cite.reporter)
        if rep is None:
            continue  # reporter_known already reported this
        if rep.volume_plausible(cite.volume):
            yield Finding(
                check="volume_plausible",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Volume {cite.volume} is within range for {rep.cite}.",
                location=_loc(cite),
            )
        else:
            yield Finding(
                check="volume_plausible",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"Volume {cite.volume} is beyond the volumes published in "
                    f"{rep.cite} (about {rep.last_volume})."
                ),
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={
                    "volume": cite.volume,
                    "approx_last_volume": rep.last_volume,
                    "note": "volume ceilings are approximate and drift upward",
                },
            )


def check_series_year(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Was the reporter series publishing in the year given?"""
    for cite in doc.cases:
        rep = reporters.lookup(cite.reporter)
        if rep is None or cite.year is None:
            continue
        if rep.covers_year(cite.year):
            yield Finding(
                check="series_year_consistent",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"{rep.cite} was publishing in {cite.year}.",
                location=_loc(cite),
            )
            continue

        span = f"{rep.first_year}-{rep.last_year or 'present'}"
        better = reporters.series_for_year(rep.family, cite.year)
        suggestion = None
        if better and better.cite != rep.cite:
            suggestion = (
                f"The {rep.family} series publishing in {cite.year} was "
                f"{better.cite}. Did you mean {cite.volume} {better.cite} {cite.page}?"
            )
        yield Finding(
            check="series_year_consistent",
            outcome=Outcome.FAIL,
            subject=cite.label,
            message=(
                f"No case in {rep.cite} was decided in {cite.year}: the series "
                f"covers {span}."
            ),
            severity=Severity.CRITICAL,
            location=_loc(cite),
            evidence={"reporter": rep.cite, "series_years": span, "cited_year": cite.year},
            suggestion=suggestion,
        )


def check_court_reporter_consistent(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does the court in the parenthetical belong in that reporter?"""
    for cite in doc.cases:
        rep = reporters.lookup(cite.reporter)
        if rep is None or not cite.court:
            continue
        court = cite.court.strip()
        if not court:
            continue

        is_circuit = bool(_CIRCUIT_RE.search(court))
        is_district = bool(_DISTRICT_RE.search(court)) and not is_circuit
        is_bankruptcy = bool(_BAP_RE.search(court))
        problem: str | None = None

        if rep.cite in _SCOTUS_REPORTERS and (is_circuit or is_district):
            problem = (
                f"{rep.cite} publishes only Supreme Court decisions, but the "
                f"parenthetical names a lower court ({court})."
            )
        elif rep.cite in _CIRCUIT_REPORTERS and is_district and not is_bankruptcy:
            early_federal = rep.cite in ("F.", "F.2d") and (
                cite.year is None or cite.year < _F_SERIES_DISTRICT_CUTOFF
            )
            if not early_federal:
                problem = (
                    f"{rep.cite} publishes courts of appeals decisions, but the "
                    f"parenthetical names a district court ({court}). District "
                    "court opinions of this era appear in F. Supp."
                )
        elif rep.cite in _DISTRICT_REPORTERS and is_circuit:
            problem = (
                f"{rep.cite} publishes district court decisions, but the "
                f"parenthetical names a court of appeals ({court})."
            )
        elif rep.jurisdiction == "scotus" and _SCOTUS_RE.search(court) and is_circuit:
            problem = f"Conflicting courts in the parenthetical ({court})."

        if problem:
            yield Finding(
                check="court_reporter_consistent",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=problem,
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={"reporter": rep.cite, "court": court},
            )
        else:
            yield Finding(
                check="court_reporter_consistent",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Court {court!r} is consistent with {rep.cite}.",
                location=_loc(cite),
            )


def check_pincite_sane(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the pincite a page that could belong to this opinion?"""
    max_span = int(ctx.opt("max_opinion_pages", 400))
    for cite in doc.cases:
        if not cite.pincite:
            continue
        lo, hi = cite.pincite
        if lo < cite.page:
            yield Finding(
                check="pincite_sane",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"Pincite {cite.pincite_text} precedes the opinion's first "
                    f"page ({cite.page})."
                ),
                severity=Severity.MAJOR,
                location=_loc(cite),
                evidence={"first_page": cite.page, "pincite": list(cite.pincite)},
            )
        elif hi > cite.page + max_span:
            yield Finding(
                check="pincite_sane",
                outcome=Outcome.WARN,
                subject=cite.label,
                message=(
                    f"Pincite {cite.pincite_text} is {hi - cite.page} pages past "
                    f"the first page, which would be an unusually long opinion."
                ),
                severity=Severity.MINOR,
                location=_loc(cite),
                evidence={"first_page": cite.page, "pincite": list(cite.pincite)},
            )
        else:
            yield Finding(
                check="pincite_sane",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Pincite {cite.pincite_text} is plausible for page {cite.page}.",
                location=_loc(cite),
            )


def check_year_not_future(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the decision year in the past, relative to the document?"""
    doc_year = doc.date.year if doc.date else None
    this_year = _dt.date.today().year
    ceiling = doc_year or this_year
    for cite in doc.cases:
        if cite.year is None:
            continue
        if cite.year <= ceiling:
            yield Finding(
                check="year_not_future",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Decision year {cite.year} is not in the future.",
                location=_loc(cite),
            )
        else:
            basis = f"the document's date ({doc_year})" if doc_year else f"the current year ({this_year})"
            yield Finding(
                check="year_not_future",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=f"Decision year {cite.year} is after {basis}.",
                severity=Severity.CRITICAL,
                location=_loc(cite),
                evidence={"cited_year": cite.year, "ceiling": ceiling},
            )


def check_citation_consistency(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the same citation used for one case, and one case for one citation?

    Two different case names on the same volume/reporter/page is close to
    conclusive evidence that at least one of them is invented, and it needs no
    library to detect.
    """
    by_cite: dict[str, list[CaseCitation]] = defaultdict(list)
    by_name: dict[str, list[CaseCitation]] = defaultdict(list)
    for cite in doc.cases:
        by_cite[cite.base].append(cite)
        if cite.case_name:
            by_name[normalize_case_name(cite.case_name)].append(cite)

    for base, group in by_cite.items():
        names = [c.case_name for c in group if c.case_name]
        distinct: list[str] = []
        for name in names:
            if not any(case_names_match(name, seen)[0] for seen in distinct):
                distinct.append(name)
        if len(distinct) > 1:
            for cite in group:
                yield Finding(
                    check="citation_consistency",
                    outcome=Outcome.FAIL,
                    subject=cite.label,
                    message=(
                        f"{base} is attributed to more than one case in this "
                        f"document: {'; '.join(distinct)}."
                    ),
                    severity=Severity.CRITICAL,
                    location=_loc(cite),
                    evidence={"citation": base, "names": distinct},
                    suggestion="At least one of these attributions is wrong.",
                )
        elif group:
            yield Finding(
                check="citation_consistency",
                outcome=Outcome.PASS,
                subject=group[0].label,
                message=f"{base} is used consistently.",
                location=_loc(group[0]),
            )

    for name, group in by_name.items():
        same_reporter: dict[str, set[str]] = defaultdict(set)
        for cite in group:
            same_reporter[cite.reporter].add(cite.base)
        for reporter, bases in same_reporter.items():
            if len(bases) > 1:
                for cite in group:
                    if cite.reporter != reporter:
                        continue
                    yield Finding(
                        check="citation_consistency",
                        outcome=Outcome.WARN,
                        subject=cite.label,
                        message=(
                            f"This case is cited to {reporter} at more than one "
                            f"page: {', '.join(sorted(bases))}."
                        ),
                        severity=Severity.MAJOR,
                        location=_loc(cite),
                        evidence={"citations": sorted(bases)},
                    )


def check_short_form_antecedent(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does every ``id.``/``supra`` have a full citation before it?"""
    # No trailing \b after "id\.": a period followed by a space is not a word
    # boundary, so "\bid\.\b" never matches "Id. at 445".
    pattern = re.compile(r"(?:\bid\.|\bibid\.|\bsupra\b)", re.IGNORECASE)
    cites = sorted(doc.citations, key=lambda c: c.span.start)
    if not pattern.search(doc.text):
        return
    for m in pattern.finditer(doc.text):
        line = doc.text.count("\n", 0, m.start()) + 1
        earlier = [c for c in cites if c.span.end <= m.start()]
        token = m.group(0)
        subject = f"{token} (line {line})"
        if earlier:
            yield Finding(
                check="short_form_antecedent",
                outcome=Outcome.PASS,
                subject=subject,
                message=f"{token} follows {earlier[-1].label}.",
                location=Location(line=line),
            )
        else:
            yield Finding(
                check="short_form_antecedent",
                outcome=Outcome.FAIL,
                subject=subject,
                message=(
                    f"{token} appears with no full citation before it, so it "
                    "refers to nothing."
                ),
                severity=Severity.MAJOR,
                location=Location(line=line),
            )


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

CHECKS: tuple[Check, ...] = (
    Check(
        name="reporter_known",
        description="Reporter abbreviation is a real reporter",
        fn=check_reporter_known,
        severity=Severity.CRITICAL,
        group="format",
    ),
    Check(
        name="volume_plausible",
        description="Volume number is within the reporter's published range",
        fn=check_volume_plausible,
        group="format",
    ),
    Check(
        name="series_year_consistent",
        description="Reporter series was publishing in the year cited",
        fn=check_series_year,
        severity=Severity.CRITICAL,
        group="format",
    ),
    Check(
        name="court_reporter_consistent",
        description="Court in the parenthetical belongs in that reporter",
        fn=check_court_reporter_consistent,
        group="format",
    ),
    Check(
        name="pincite_sane",
        description="Pincite could fall inside the cited opinion",
        fn=check_pincite_sane,
        group="format",
    ),
    Check(
        name="year_not_future",
        description="Decision predates the document",
        fn=check_year_not_future,
        severity=Severity.CRITICAL,
        group="format",
    ),
    Check(
        name="citation_consistency",
        description="One citation maps to one case throughout the document",
        fn=check_citation_consistency,
        severity=Severity.CRITICAL,
        group="format",
    ),
    Check(
        name="short_form_antecedent",
        description="id./supra has a full citation before it",
        fn=check_short_form_antecedent,
        group="format",
    ),
)

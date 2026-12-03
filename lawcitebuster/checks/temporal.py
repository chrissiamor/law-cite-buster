"""Temporal checks: is the document relying on the right version of the law?

Statutes and regulations are moving targets.  A quotation can be verbatim
accurate against the current text and still be wrong for the document, if the
provision was amended after the conduct at issue.  A checker that silently
validated against today's text would launder that error into a pass, so when
the version checked is not the version the document needs, that is reported.
"""

from __future__ import annotations

import datetime as _dt
from typing import Iterator

from ..providers.prefetched import SESSION_LAW_CODES
from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..parse import Document
from ..providers import LookupStatus
from .authority import lookup_case, lookup_statute


def _parse_date(value: str | None) -> _dt.date | None:
    if not value:
        return None
    try:
        return _dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def check_authority_version(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Was the provision verified as of the date the document needs?"""
    needed = _parse_date(ctx.as_of) or doc.date
    for statute in doc.statutes:
        if statute.code == "§" or statute.code in SESSION_LAW_CODES:
            continue
        result = lookup_statute(ctx, statute)
        if result.status is not LookupStatus.FOUND or not result.authority:
            continue
        loc = Location(line=statute.line, span=(statute.span.start, statute.span.end))
        checked = _parse_date(result.authority.date_filed) or _parse_date(
            result.authority.raw.get("as_of")
        )

        if checked is None:
            yield Finding(
                check="authority_version",
                outcome=Outcome.SKIP,
                subject=statute.label,
                message=(
                    f"{result.provider} did not say which version of this "
                    "provision it returned."
                ),
                severity=Severity.MAJOR,
                location=loc,
            )
        elif needed is None:
            yield Finding(
                check="authority_version",
                outcome=Outcome.WARN,
                subject=statute.label,
                message=(
                    f"Verified against the text in force on {checked.isoformat()}. "
                    "The document gives no date, so whether that is the right "
                    "version could not be determined."
                ),
                severity=Severity.MINOR,
                location=loc,
                suggestion="Pass --as-of to check against the text in force on a given date.",
            )
        elif abs((checked - needed).days) <= int(ctx.opt("version_tolerance_days", 31)):
            yield Finding(
                check="authority_version",
                outcome=Outcome.PASS,
                subject=statute.label,
                message=f"Verified against the version in force on {checked.isoformat()}.",
                location=loc,
            )
        else:
            direction = "after" if checked > needed else "before"
            yield Finding(
                check="authority_version",
                outcome=Outcome.WARN,
                subject=statute.label,
                message=(
                    f"Verified against the {checked.isoformat()} text, which is "
                    f"{direction} the date this document speaks as of "
                    f"({needed.isoformat()}). Any amendment in between is not "
                    "reflected in this result."
                ),
                severity=Severity.MAJOR,
                location=loc,
                evidence={"checked_as_of": checked.isoformat(), "needed": needed.isoformat()},
            )


def check_provision_repealed(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Has the cited provision been repealed or superseded outright?"""
    for statute in doc.statutes:
        if statute.code == "§" or statute.code in SESSION_LAW_CODES:
            continue
        result = lookup_statute(ctx, statute)
        if result.status is not LookupStatus.FOUND or not result.authority:
            continue
        authority = result.authority
        loc = Location(line=statute.line, span=(statute.span.start, statute.span.end))

        if authority.repealed_on:
            detail = (
                f" Now: {authority.superseded_by}." if authority.superseded_by else ""
            )
            yield Finding(
                check="provision_repealed",
                outcome=Outcome.FAIL,
                subject=statute.label,
                message=(
                    f"{statute.label} was repealed on {authority.repealed_on}."
                    + detail
                ),
                severity=Severity.CRITICAL,
                location=loc,
                evidence={
                    "repealed_on": authority.repealed_on,
                    "superseded_by": authority.superseded_by,
                },
                suggestion="Cite the provision now in force, or the version in force at the relevant time and say so.",
            )
        elif authority.superseded_by:
            yield Finding(
                check="provision_repealed",
                outcome=Outcome.FAIL,
                subject=statute.label,
                message=(
                    f"{statute.label} is no longer the operative citation: "
                    f"{authority.superseded_by}."
                ),
                severity=Severity.CRITICAL,
                location=loc,
                evidence={"superseded_by": authority.superseded_by},
            )
        elif not authority.tracks_versions:
            yield Finding(
                check="provision_repealed",
                outcome=Outcome.SKIP,
                subject=statute.label,
                message=(
                    f"Whether this provision is still in force was not checked: "
                    f"{result.provider} does not track repeal or amendment."
                ),
                severity=Severity.CRITICAL,
                location=loc,
            )
        else:
            yield Finding(
                check="provision_repealed",
                outcome=Outcome.PASS,
                subject=statute.label,
                message=f"Still in force according to {result.provider}.",
                location=loc,
            )


def check_provision_amended_since(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Has the provision been amended since the document's date?

    This is the check that answers "is the law I cited out of date". A
    document can cite a live provision, quote it verbatim, and still be
    describing law that has since changed; nothing else in the suite notices.
    """
    needed = _parse_date(ctx.as_of) or doc.date
    for statute in doc.statutes:
        if statute.code == "§" or statute.code in SESSION_LAW_CODES:
            continue
        result = lookup_statute(ctx, statute)
        if result.status is not LookupStatus.FOUND or not result.authority:
            continue
        authority = result.authority
        loc = Location(line=statute.line, span=(statute.span.start, statute.span.end))

        if not authority.tracks_versions:
            yield Finding(
                check="provision_amended_since",
                outcome=Outcome.SKIP,
                subject=statute.label,
                message=(
                    f"Amendment history not checked: {result.provider} does not "
                    "report when this provision changed."
                ),
                severity=Severity.MAJOR,
                location=loc,
            )
            continue

        # A version with no start date is the baseline (as enacted, or where
        # the source's history begins), not an amendment.
        amendments = [v for v in authority.versions if v.effective_from]
        if not amendments:
            yield Finding(
                check="provision_amended_since",
                outcome=Outcome.PASS,
                subject=statute.label,
                message=f"No amendments recorded in {result.provider}.",
                location=loc,
            )
            continue

        if needed is None:
            # Without the document's date the question cannot be settled,
            # but the reader can act on it: here is when it changed.
            when = ", ".join(v.effective_from or "?" for v in amendments)
            yield Finding(
                check="provision_amended_since",
                outcome=Outcome.WARN,
                subject=statute.label,
                message=(
                    f"Amended {len(amendments)} time(s) according to "
                    f"{result.provider}: {when}. No date was found in the "
                    "document, so confirm it relies on the text as amended."
                ),
                severity=Severity.MINOR,
                location=loc,
                evidence={"amendments": when},
            )
            continue

        later = authority.amendments_after(needed.isoformat())
        if not later:
            yield Finding(
                check="provision_amended_since",
                outcome=Outcome.PASS,
                subject=statute.label,
                message=(
                    f"Unchanged since {needed.isoformat()}."
                ),
                location=loc,
            )
            continue

        dates = ", ".join(v.effective_from or "?" for v in later)
        notes = "; ".join(v.note for v in later if v.note)
        yield Finding(
            check="provision_amended_since",
            outcome=Outcome.FAIL,
            subject=statute.label,
            message=(
                f"{statute.label} has been amended {len(later)} time(s) since "
                f"this document's date ({needed.isoformat()}): {dates}."
                + (f" {notes}." if notes else "")
            ),
            severity=Severity.CRITICAL,
            location=loc,
            evidence={
                "document_date": needed.isoformat(),
                "amendments_after": dates,
                "notes": notes,
            },
            suggestion=(
                "The text in force today is not the text this document relies "
                "on. Re-read the provision as amended."
            ),
        )


def check_authority_predates_document(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Was the cited decision handed down before the document was written?"""
    doc_date = _parse_date(ctx.as_of) or doc.date
    if doc_date is None:
        return
    for cite in doc.cases:
        result = lookup_case(ctx, cite)
        if result.status is not LookupStatus.FOUND or not result.authority:
            continue
        filed = _parse_date(result.authority.date_filed)
        if filed is None:
            continue
        loc = Location(line=cite.line, span=(cite.span.start, cite.span.end))
        if filed <= doc_date:
            yield Finding(
                check="authority_predates_document",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"Decided {filed.isoformat()}, before the document's date.",
                location=loc,
            )
        else:
            yield Finding(
                check="authority_predates_document",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"Decided {filed.isoformat()}, after this document's date "
                    f"({doc_date.isoformat()})."
                ),
                severity=Severity.MAJOR,
                location=loc,
                evidence={"date_filed": filed.isoformat(), "document_date": doc_date.isoformat()},
            )


CHECKS: tuple[Check, ...] = (
    Check(
        name="provision_repealed",
        description="Cited provision has not been repealed or superseded",
        fn=check_provision_repealed,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="temporal",
    ),
    Check(
        name="provision_amended_since",
        description="Cited provision has not been amended since the document's date",
        fn=check_provision_amended_since,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="temporal",
    ),
    Check(
        name="authority_version",
        description="Provision verified as of the date the document needs",
        fn=check_authority_version,
        needs_library=True,
        group="temporal",
    ),
    Check(
        name="authority_predates_document",
        description="Cited decision predates the document",
        fn=check_authority_predates_document,
        needs_library=True,
        group="temporal",
    ),
)

"""Quotation checks: does the source actually contain the quoted words?

This is the closest analogue to PoseBusters' energy check.  A citation can be
real, the case name right, the pincite in range, and the quotation still
invented.  Verifying quoted language is the single most valuable thing this
package does, and it is only possible when the library returns full opinion
text, so the distinction between "checked and wrong" and "no text to check
against" is kept visible.
"""

from __future__ import annotations

from typing import Iterator

from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..parse import CaseCitation, Document, StatuteCitation
from ..providers import LookupStatus
from ..textutil import best_window_ratio, normalize_for_quote_search, quote_fragments, snippet
from .authority import lookup_case, lookup_statute

_DEFERRED = (
    "the lookup service fetches opinions a few at a time to stay within "
    "its sources' limits, and this one was still waiting when the run "
    "ended. Running the check again picks it up, since earlier answers "
    "are remembered."
)


def _matches_a_superseded_version(
    authority, fragments: list[str], floor: float
) -> bool:
    """Whether the fragments match a version of the provision no longer in force."""
    for version in authority.versions:
        if version.current:
            continue
        hay = normalize_for_quote_search(version.text)
        worst = 1.0
        for fragment in fragments:
            if fragment in hay:
                continue
            worst = min(worst, best_window_ratio(fragment, hay))
        if worst >= floor:
            return True
    return False


def check_quote_attributed(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is every substantial quotation near a citation?"""
    min_words = int(ctx.opt("attribution_min_words", 8))
    for quote in doc.quotes:
        if quote.word_count < min_words:
            continue
        loc = Location(line=quote.line, span=(quote.span.start, quote.span.end))
        if quote.attributed_to is not None:
            yield Finding(
                check="quote_attributed",
                outcome=Outcome.PASS,
                subject=quote.label,
                message=f"Attributed to {quote.attributed_to.label}.",
                location=loc,
            )
        else:
            yield Finding(
                check="quote_attributed",
                outcome=Outcome.WARN,
                subject=quote.label,
                message=(
                    f"A {quote.word_count}-word quotation with no citation "
                    "within range."
                ),
                severity=Severity.MAJOR,
                location=loc,
                suggestion="Add a citation, or make clear the words are not a quotation.",
            )


def _appears_in(fragments: list[str], haystack: str, floor: float) -> bool:
    """Every fragment is in ``haystack``: verbatim, or close to it near a
    place where its first words occur. Cheap enough to run against every
    opinion a brief cites."""
    for fragment in fragments:
        if fragment in haystack:
            continue
        anchor = " ".join(fragment.split()[:3])
        if len(anchor) < 8 or anchor not in haystack:
            return False
        if best_window_ratio(fragment, haystack) < floor:
            return False
    return True


def _other_sources(doc: Document, ctx: CheckContext, exclude: object):
    """(label, normalized text) for every other authority in this document
    whose text the library returned."""
    seen: set[str] = set()
    for cite in list(doc.cases) + [s for s in doc.statutes if s.code != "§"]:
        if cite is exclude:
            continue
        result = lookup_case(ctx, cite) if isinstance(cite, CaseCitation) else lookup_statute(ctx, cite)
        a = result.authority
        if result.status is not LookupStatus.FOUND or not a or not a.text:
            continue
        key = getattr(cite, "base", None) or cite.label
        if key in seen:
            continue
        seen.add(key)
        yield cite.label, normalize_for_quote_search(a.text)


def check_quote_supported(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Do the quoted words appear in the cited authority?"""
    misquote_floor = float(ctx.opt("misquote_ratio", 0.85))
    min_words = int(ctx.opt("quote_min_words", 4))
    other_cache: list[tuple[str, str]] | None = None

    for quote in doc.quotes:
        loc = Location(line=quote.line, span=(quote.span.start, quote.span.end))
        target = quote.attributed_to
        if target is None:
            continue  # quote_attributed owns this case

        if isinstance(target, CaseCitation) and target.outside:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.SKIP,
                subject=quote.label,
                message=(
                    f"Not covered: the quotation is from {target.label}, "
                    f"{target.outside}, outside the libraries this tool checks."
                ),
                severity=Severity.MINOR,
                location=loc,
                evidence={"coverage": "outside"},
            )
            continue
        if isinstance(target, CaseCitation):
            result = lookup_case(ctx, target)
        elif isinstance(target, StatuteCitation):
            if target.code == "§":
                continue
            result = lookup_statute(ctx, target)
        else:  # pragma: no cover - defensive
            continue

        if result.status is not LookupStatus.FOUND or not result.authority:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.SKIP,
                subject=quote.label,
                message=(
                    f"Cannot check the quotation: {target.label} was not "
                    "retrieved from the library."
                ),
                severity=Severity.CRITICAL,
                location=loc,
            )
            continue

        authority = result.authority
        if not authority.text:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.SKIP,
                subject=quote.label,
                message=(
                    "Quotation not checked yet: " + _DEFERRED
                    if authority.deferred else
                    f"Cannot check the quotation: {result.provider} returned no "
                    f"text for {target.label}."
                ),
                severity=Severity.CRITICAL,
                location=loc,
            )
            continue

        haystack = normalize_for_quote_search(authority.text)
        fragments = quote_fragments(quote.text, min_words=min_words)
        if not fragments:
            continue

        missing: list[str] = []
        scores: list[float] = []
        for fragment in fragments:
            if fragment in haystack:
                scores.append(1.0)
                continue
            score = best_window_ratio(fragment, haystack)
            scores.append(score)
            if score < misquote_floor:
                missing.append(fragment)

        worst = min(scores) if scores else 0.0
        partial = "" if authority.text_is_complete else (
            " Note: the library returned only an excerpt, so a miss here is "
            "weaker evidence than it looks."
        )

        if not missing and worst >= 0.999:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.PASS,
                subject=quote.label,
                message=f"Found verbatim in {target.label}.",
                location=loc,
                evidence={"authority": target.base if isinstance(target, CaseCitation) else target.label},
            )
        elif not missing:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.WARN,
                subject=quote.label,
                message=(
                    f"Close but not verbatim in {target.label} (closest match "
                    f"{worst:.2f})." + partial
                ),
                severity=Severity.MAJOR,
                location=loc,
                evidence={
                    "similarity": round(worst, 3),
                    "source_near": snippet(authority.text, fragments[0]),
                },
                suggestion="Quote the source exactly, or mark the alteration.",
            )
        elif not authority.text_is_complete:
            yield Finding(
                check="quote_supported",
                outcome=Outcome.SKIP,
                subject=quote.label,
                message=(
                    f"Not found in the excerpt of {target.label} available from "
                    f"{result.provider}; full text needed to decide." + partial
                ),
                severity=Severity.CRITICAL,
                location=loc,
                evidence={"similarity": round(worst, 3)},
            )
        elif _matches_a_superseded_version(authority, fragments, misquote_floor):
            # The words are real but belong to an earlier text of this
            # provision. quote_is_current_text reports that precisely; a bare
            # "not found" here would be true but misleading.
            continue
        else:
            # Before calling the words invented: a brief often quotes one
            # case through another ("quoting X"), and the reader may have
            # tied the quotation to the wrong one of two nearby citations.
            # If the words are in another authority this brief cites, say so.
            if other_cache is None:
                other_cache = list(_other_sources(doc, ctx, exclude=None))
            elsewhere = next(
                (label for label, text in other_cache
                 if label != target.label and _appears_in(fragments, text, misquote_floor)),
                None,
            )
            if elsewhere:
                yield Finding(
                    check="quote_supported",
                    outcome=Outcome.WARN,
                    subject=quote.label,
                    message=(
                        f"Not found in {target.label}, but these words appear in "
                        f"{elsewhere}, also cited in this document. Check which "
                        "authority the quotation belongs to."
                    ),
                    severity=Severity.MINOR,
                    location=loc,
                    evidence={"found_in": elsewhere, "similarity": round(worst, 3)},
                )
                continue
            yield Finding(
                check="quote_supported",
                outcome=Outcome.FAIL,
                subject=quote.label,
                message=(
                    f"These words do not appear in {target.label} (closest "
                    f"match {worst:.2f})."
                ),
                severity=Severity.CRITICAL,
                location=loc,
                evidence={
                    "similarity": round(worst, 3),
                    "unmatched_fragment": missing[0][:160],
                },
                suggestion=(
                    "Either the quotation is invented or it belongs to a "
                    "different authority. Check it against the opinion itself."
                ),
            )


def check_quote_is_current_text(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does a quoted provision match the text now in force, or an old one?

    The failure this catches is invisible to every other check in the suite.
    The citation is real, the provision exists, the quotation is word-perfect
    -- against a version of the law that has since been amended. Quoting the
    superseded text of a live provision reads as authority and is wrong.
    """
    misquote_floor = float(ctx.opt("misquote_ratio", 0.85))
    min_words = int(ctx.opt("quote_min_words", 4))

    for quote in doc.quotes:
        target = quote.attributed_to
        if not isinstance(target, StatuteCitation) or target.code == "§":
            continue
        loc = Location(line=quote.line, span=(quote.span.start, quote.span.end))

        result = lookup_statute(ctx, target)
        if result.status is not LookupStatus.FOUND or not result.authority:
            continue
        authority = result.authority

        if not authority.versions:
            if authority.tracks_versions:
                continue  # no amendments on record; quote_supported covers it
            yield Finding(
                check="quote_is_current_text",
                outcome=Outcome.SKIP,
                subject=quote.label,
                message=(
                    f"Cannot tell whether this quotes the current text of "
                    f"{target.label}: {result.provider} keeps no version history."
                ),
                severity=Severity.MAJOR,
                location=loc,
            )
            continue

        fragments = quote_fragments(quote.text, min_words=min_words)
        if not fragments:
            continue

        def score_against(text: str) -> float:
            hay = normalize_for_quote_search(text)
            worst = 1.0
            for fragment in fragments:
                if fragment in hay:
                    continue
                worst = min(worst, best_window_ratio(fragment, hay))
            return worst

        current = authority.current_version()
        current_score = score_against(current.text) if current else 0.0
        if current_score >= misquote_floor:
            yield Finding(
                check="quote_is_current_text",
                outcome=Outcome.PASS,
                subject=quote.label,
                message=f"Matches the text of {target.label} now in force.",
                location=loc,
            )
            continue

        # Not in the current text. Does it match a version that used to be?
        superseded = [
            (v, score_against(v.text))
            for v in authority.versions
            if not v.current
        ]
        matches = [(v, s) for v, s in superseded if s >= misquote_floor]
        if not matches:
            continue  # not in any version; quote_supported reports that

        best, best_score = max(matches, key=lambda pair: pair[1])
        replaced_on = best.effective_to or "an unrecorded date"
        yield Finding(
            check="quote_is_current_text",
            outcome=Outcome.FAIL,
            subject=quote.label,
            message=(
                f"This quotes {target.label} as it read before "
                f"{replaced_on}, not as it reads now. That version was "
                f"{best.label}"
                + (f" ({best.note})" if best.note else "")
                + "."
            ),
            severity=Severity.CRITICAL,
            location=loc,
            evidence={
                "matched_version": best.label,
                "superseded_on": best.effective_to,
                "match_score": round(best_score, 3),
                "current_text_score": round(current_score, 3),
                "note": best.note,
            },
            suggestion=(
                "Quote the provision as currently in force, or state expressly "
                "that you are quoting the earlier version and why it governs."
            ),
        )


CHECKS: tuple[Check, ...] = (
    Check(
        name="quote_attributed",
        description="Substantial quotations carry a citation",
        fn=check_quote_attributed,
        group="quotes",
    ),
    Check(
        name="quote_supported",
        description="Quoted words appear in the cited authority",
        fn=check_quote_supported,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="quotes",
    ),
    Check(
        name="quote_is_current_text",
        description="Quoted provision matches the text now in force",
        fn=check_quote_is_current_text,
        severity=Severity.CRITICAL,
        needs_library=True,
        group="quotes",
    ),
)

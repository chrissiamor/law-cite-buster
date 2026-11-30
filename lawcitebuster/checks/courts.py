"""Court validation via courts-db.

Separate from ``citation.py`` so that the hand-written regex checks there keep
working untouched when courts-db is not installed. This check reports SKIP in
that case, which is the usual rule: a check that could not run never passes.

Two things it does that the regexes cannot:

* confirms the parenthetical names a court that exists, out of ~2,800
* reads the court's *type* from the database, so "a district court in a
  circuit reporter" is decided on real data rather than on a pattern that
  guesses from the shape of the abbreviation

A court that fails to resolve is a WARN, not a FAIL. courts-db covers the
abbreviations in wide use but not all of them -- "N.Y." as a court, for
instance, is absent -- so a miss is at least as likely to be a gap in the
data as an error in the brief, and failing on it would produce exactly the
false accusations this suite is built to avoid.
"""

from __future__ import annotations

from typing import Iterator

from .. import reporters
from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..integrations import court_type, courts_db_available, resolve_court
from ..parse import Document

#: Which court type belongs in which reporter family.
_EXPECTED_TYPE: dict[str, tuple[str, ...]] = {
    "U.S.": ("appellate",),
    "S. Ct.": ("appellate",),
    "L. Ed.": ("appellate",),
    "L. Ed. 2d": ("appellate",),
    "F.": ("appellate", "trial"),  # pre-1932 volumes carried district courts
    "F.2d": ("appellate", "trial"),
    "F.3d": ("appellate",),
    "F.4th": ("appellate",),
    "F. App'x": ("appellate",),
    "F. Supp.": ("trial",),
    "F. Supp. 2d": ("trial",),
    "F. Supp. 3d": ("trial",),
    "F.R.D.": ("trial",),
    "B.R.": ("bankruptcy", "trial", "appellate"),
}

#: Federal reporters whose type expectation only holds from this year on.
_F_SERIES_DISTRICT_CUTOFF = 1932


def check_court_known(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is the court in the parenthetical a real court?"""
    if not courts_db_available():
        yield Finding(
            check="court_known",
            outcome=Outcome.SKIP,
            subject="<document>",
            message=(
                "Court abbreviations were not validated: courts-db is not "
                "installed. Install it with `pip install lawcitebuster[citations]`."
            ),
            severity=Severity.MINOR,
        )
        return

    for cite in doc.cases:
        if not cite.court:
            continue
        loc = Location(line=cite.line, span=(cite.span.start, cite.span.end))
        court = resolve_court(cite.court)

        if court is None:
            yield Finding(
                check="court_known",
                outcome=Outcome.WARN,
                subject=cite.label,
                message=(
                    f"{cite.court!r} does not match any court abbreviation in "
                    "courts-db. It may be a variant spelling the database does "
                    "not carry, or it may not be a real court."
                ),
                severity=Severity.MINOR,
                location=loc,
                evidence={"court": cite.court},
                suggestion="Check the abbreviation against a citation guide.",
            )
            continue

        name = str(court.get("name") or court.get("id") or "")
        kind = court.get("type")
        rep = reporters.lookup(cite.reporter)
        expected = _EXPECTED_TYPE.get(rep.cite) if rep else None

        early_federal = (
            rep is not None
            and rep.cite in ("F.", "F.2d")
            and (cite.year is None or cite.year < _F_SERIES_DISTRICT_CUTOFF)
        )

        if expected and kind and kind not in expected and not early_federal:
            yield Finding(
                check="court_known",
                outcome=Outcome.FAIL,
                subject=cite.label,
                message=(
                    f"{cite.court!r} is {name}, "
                    f"{'an' if kind[:1].lower() in 'aeiou' else 'a'} {kind} "
                    f"court, but {rep.cite} publishes "
                    f"{' or '.join(expected)} decisions."
                ),
                severity=Severity.MAJOR,
                location=loc,
                evidence={
                    "court": cite.court,
                    "court_id": court.get("id"),
                    "court_type": kind,
                    "reporter": rep.cite if rep else None,
                    "expected_types": list(expected),
                },
            )
        else:
            yield Finding(
                check="court_known",
                outcome=Outcome.PASS,
                subject=cite.label,
                message=f"{cite.court!r} resolves to {name} ({kind or 'type unknown'}).",
                location=loc,
                evidence={"court_id": court.get("id"), "court_type": kind},
            )


CHECKS: tuple[Check, ...] = (
    Check(
        name="court_known",
        description="Court in the parenthetical is a real court (needs courts-db)",
        fn=check_court_known,
        severity=Severity.MINOR,
        group="format",
    ),
)

"""Law-Cite-Buster -- plausibility and fact checks for legal documents.

A deliberate analogue of PoseBusters, which checks whether a predicted
molecular pose is physically possible before anyone trusts its RMSD score.
The same gap exists in legal drafting: a citation can look perfectly
well-formed, sit in a real reporter, and refer to nothing at all.

What this package does and does not claim:

* It checks **verifiable, mechanical** properties: does the reporter exist,
  could the series have published in that year, does the authority exist in a
  law library, is the case name the one at that citation, do the quoted words
  appear in the opinion, do internal cross-references resolve.
* It does **not** check whether an argument is sound, whether an authority is
  on point, or whether the law was applied correctly. Those are not mechanical
  properties and no package can check them.
* An unverifiable citation is reported as unverified, never as valid.

Basic use::

    import lawcitebuster

    report = lawcitebuster.bust_file("brief.docx", corpus="./library")
    print(report.verdict())
    for finding in report.failures:
        print(finding.check, finding.subject, finding.message)
"""

from __future__ import annotations

from typing import Any, Iterable

from .core import (
    Check,
    CheckContext,
    Finding,
    LawCiteBuster,
    Location,
    Outcome,
    Report,
    Severity,
)
from .parse import Document, parse_document, parse_file

__version__ = "0.7.0"

__all__ = [
    "Check",
    "CheckContext",
    "Document",
    "Finding",
    "LawCiteBuster",
    "Location",
    "Outcome",
    "Report",
    "Severity",
    "__version__",
    "bust",
    "bust_file",
    "parse_document",
    "parse_file",
]


def _make_buster(
    corpus: str | None,
    courtlistener: bool,
    courtlistener_token: str | None,
    ecfr: bool,
    cache: str | None,
    include: Iterable[str] | None,
    exclude: Iterable[str] | None,
    groups: Iterable[str] | None,
    all_checks: bool,
    config: dict[str, Any] | None,
) -> LawCiteBuster:
    from .checks import select
    from .providers import build_library

    library = build_library(
        corpus=corpus,
        courtlistener=courtlistener,
        courtlistener_token=courtlistener_token,
        ecfr=ecfr,
        cache_path=cache,
    )
    checks = select(
        include=include, exclude=exclude, groups=groups, all_checks=all_checks
    )
    return LawCiteBuster(checks, library=library, config=dict(config or {}))


def bust(
    text: str,
    name: str = "<document>",
    *,
    corpus: str | None = None,
    courtlistener: bool = False,
    courtlistener_token: str | None = None,
    ecfr: bool = False,
    cache: str | None = None,
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    groups: Iterable[str] | None = None,
    all_checks: bool = False,
    config: dict[str, Any] | None = None,
) -> Report:
    """Check a document given as a string."""
    buster = _make_buster(
        corpus, courtlistener, courtlistener_token, ecfr, cache,
        include, exclude, groups, all_checks, config,
    )
    doc = parse_document(text, name=name)
    report = buster.bust(doc, name=name)
    if buster.library is not None and getattr(buster.library, "cache", None) is not None:
        buster.library.cache.flush()
        report.stats["library"] = ",".join(buster.library.names)
        report.stats["library_calls"] = buster.library.calls
    elif buster.library is not None:
        report.stats["library"] = ",".join(buster.library.names)
        report.stats["library_calls"] = buster.library.calls
    return report


def bust_file(path: str, **kwargs: Any) -> Report:
    """Check a document on disk (``.txt``, ``.md``, ``.docx``, ``.pdf``)."""
    from .extract import read_text

    text, label = read_text(path)
    kwargs.setdefault("name", label)
    return bust(text, **kwargs)

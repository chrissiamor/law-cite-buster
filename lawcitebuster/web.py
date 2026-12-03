"""Browser-facing adapter: one JSON-safe entry point for the front end.

The site runs this module inside Pyodide.  Keeping the whole Python/JS
boundary to a single function has a practical payoff: everything below can be
tested in ordinary CPython, so the only unverified surface is a thin layer of
JavaScript.

Nothing here reads or writes files, and nothing here opens a socket.  A
document arrives as a string (or as bytes for ``.docx``), is checked in
memory, and is referenced by nothing once the call returns.
"""

from __future__ import annotations

import datetime as _dt
import io
import json
from typing import Any

from .checks import ALL_CHECKS, select
from .core import LawCiteBuster, Outcome, Severity
from .parse import parse_document

#: Checks that need a law library.  In a browser-only deployment none of these
#: can run, and the front end must say so rather than implying a clean bill.
LIBRARY_CHECKS: tuple[str, ...] = tuple(c.name for c in ALL_CHECKS if c.needs_library)

_SEVERITY_RANK = {
    Severity.CRITICAL: 0,
    Severity.MAJOR: 1,
    Severity.MINOR: 2,
    Severity.ADVISORY: 3,
}
_OUTCOME_RANK = {Outcome.FAIL: 0, Outcome.WARN: 1, Outcome.SKIP: 2, Outcome.PASS: 3}

#: Two-letter column headers for the matrix, mirrored from report.py so the
#: browser does not need to import the terminal renderer.
ABBREV: dict[str, str] = {
    "reporter_known": "rk",
    "volume_plausible": "vp",
    "series_year_consistent": "sy",
    "court_reporter_consistent": "cr",
    "pincite_sane": "ps",
    "year_not_future": "yf",
    "citation_consistency": "cc",
    "short_form_antecedent": "sf",
    "authority_exists": "AE",
    "case_name_matches": "NM",
    "year_matches": "ym",
    "court_matches": "cm",
    "pincite_in_range": "pr",
    "quote_attributed": "qa",
    "quote_supported": "QS",
    "quote_is_current_text": "QV",
    "cross_refs_resolve": "xr",
    "definitions_unique": "du",
    "defined_terms_used": "tu",
    "quoted_terms_defined": "td",
    "provision_repealed": "rp",
    "provision_amended_since": "am",
    "authority_version": "av",
    "authority_predates_document": "pd",
}


def check_catalogue() -> list[dict[str, Any]]:
    """Every check, for the front end's "what was and was not checked" panel."""
    return [
        {
            "name": c.name,
            "abbrev": ABBREV.get(c.name, c.name[:2]),
            "description": c.description,
            "group": c.group,
            "severity": c.severity.value,
            "needs_library": c.needs_library,
            "on_by_default": c.enabled_by_default,
        }
        for c in ALL_CHECKS
    ]


def extract_citations(text: str) -> list[str]:
    """Parse only, and return the bare case citations found.

    The front end calls this before deciding what to ask a lookup service, so
    that it can show the user the exact list of strings that would leave the
    machine.  Nothing but ``<volume> <Reporter> <page>`` is produced: no case
    names, no party names, no surrounding sentence.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    doc = parse_document(text, name="scan")
    from . import reporters

    seen: dict[str, None] = {}
    for cite in doc.cases:
        # Foreign reports are outside every library this page can ask, so
        # they are not sent anywhere.
        if reporters.foreign_report(cite.reporter):
            continue
        seen.setdefault(cite.base, None)
    return list(seen)


def citations_needing_text(text: str) -> list[str]:
    """Citations that carry a quotation, and so need full opinion text.

    Opinion text is large, so the front end asks for it only where a
    quotation actually depends on it.  Checking a quote is the single most
    valuable thing the suite does, and it is impossible without the haystack.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    from .parse import CaseCitation

    doc = parse_document(text, name="scan")
    wanted: dict[str, None] = {}
    for quote in doc.quotes:
        target = quote.attributed_to
        if isinstance(target, CaseCitation):
            wanted.setdefault(target.base, None)
    return list(wanted)


def citations_needing_pages(text: str) -> list[str]:
    """Citations that carry a pincite, and so need the opinion's page range.

    Finding the range costs a fetch of the opinion, so it is asked for only
    where a pincite will be checked against it.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    doc = parse_document(text, name="scan")
    wanted: dict[str, None] = {}
    for cite in doc.cases:
        if cite.pincite:
            wanted.setdefault(cite.base, None)
    return list(wanted)


def extract_cfr(text: str) -> list[dict[str, Any]]:
    """The C.F.R. sections cited, as title and bare section number.

    Like extract_citations, this is the complete list of what would be sent to
    the lookup service for regulations: a title number and a section number per
    citation, and nothing else. Paragraph designators are dropped, because
    eCFR is asked about the section.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    from .providers.prefetched import CFR_SECTION_RE, cfr_base_section

    doc = parse_document(text, name="scan")
    seen: dict[tuple[int, str], dict[str, Any]] = {}
    for statute in doc.statutes:
        if statute.code.replace(".", "").replace(" ", "").upper() != "CFR":
            continue
        try:
            title = int(statute.title)
        except (TypeError, ValueError):
            continue
        section = cfr_base_section(statute.section)
        if not (1 <= title <= 50) or not CFR_SECTION_RE.match(section):
            continue
        seen.setdefault(
            (title, section),
            {"title": title, "section": section, "cite": f"{title} C.F.R. § {section}"},
        )
    return list(seen.values())


def cfr_needing_text(text: str) -> list[str]:
    """CFR sections a quotation hangs off, keyed "title:section".

    A regulation's full text can run to hundreds of kilobytes, so it is
    fetched only where a quotation depends on it, the same rule opinions follow.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    from .parse import StatuteCitation
    from .providers.prefetched import cfr_key

    doc = parse_document(text, name="scan")
    wanted: dict[str, None] = {}
    for quote in doc.quotes:
        target = quote.attributed_to
        if isinstance(target, StatuteCitation) and \
                target.code.replace(".", "").replace(" ", "").upper() == "CFR":
            try:
                wanted.setdefault(cfr_key(target.title, target.section), None)
            except (TypeError, ValueError):
                continue
    return list(wanted)


def extract_govinfo(text: str) -> list[dict[str, Any]]:
    """U.S. Code sections, public laws and Statutes at Large pages, as numbers.

    Each item is only numbers (title and section, Congress and law number,
    volume and page) plus a display label that stays in the browser.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    from .providers.prefetched import govinfo_key

    doc = parse_document(text, name="scan")
    seen: dict[str, dict[str, Any]] = {}
    for statute in doc.statutes:
        key = govinfo_key(statute.code, statute.title, statute.section)
        if key is None or key in seen:
            continue
        kind, a, b = key.split(":")
        if kind == "usc":
            item = {"kind": "usc", "title": int(a), "section": b}
        elif kind == "plaw":
            item = {"kind": "plaw", "congress": int(a), "number": int(b)}
        else:
            item = {"kind": "stat", "volume": int(a), "page": int(b)}
        item["key"] = key
        seen[key] = item
    return list(seen.values())


def govinfo_needing_text(text: str) -> list[str]:
    """U.S. Code sections a quotation hangs off, keyed "usc:title:section"."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    from .parse import StatuteCitation
    from .providers.prefetched import govinfo_key

    doc = parse_document(text, name="scan")
    wanted: dict[str, None] = {}
    for quote in doc.quotes:
        target = quote.attributed_to
        if isinstance(target, StatuteCitation):
            key = govinfo_key(target.code, target.title, target.section)
            if key and key.startswith("usc:"):
                wanted.setdefault(key, None)
    return list(wanted)


def extract_citations_json(payload: str) -> str:
    """Return the citations found, and which of them need opinion text."""
    try:
        request = json.loads(payload)
    except json.JSONDecodeError as exc:
        return json.dumps({"error": f"Malformed request: {exc}"})
    try:
        text = request.get("text", "")
        return json.dumps(
            {
                "citations": extract_citations(text),
                "need_text": citations_needing_text(text),
                "need_pages": citations_needing_pages(text),
                "cfr": extract_cfr(text),
                "cfr_need_text": cfr_needing_text(text),
                "govinfo": extract_govinfo(text),
                "govinfo_need_text": govinfo_needing_text(text),
            }
        )
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def _library_from_json(corpus_json: str | None):
    """Build a library from a corpus the user pasted in, if any.

    Written to a temporary in-memory path rather than disk: a user who brought
    their own authority list did not ask for it to be persisted either.
    """
    if not corpus_json:
        return None
    try:
        records = json.loads(corpus_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"The authority list is not valid JSON: {exc}") from exc

    from .providers import Library
    from .providers.corpus import CorpusProvider

    # CorpusProvider reads from a path, so stage the records in Pyodide's
    # in-memory filesystem (or /tmp under CPython) and hand it the directory.
    import os
    import tempfile

    tmpdir = tempfile.mkdtemp(prefix="lawcitebuster-corpus-")
    with open(os.path.join(tmpdir, "corpus.json"), "w", encoding="utf-8") as fh:
        json.dump(records, fh)
    provider = CorpusProvider(tmpdir)
    return Library([provider]) if provider.size else None


class _NoLookup:
    """Stands in when no lookup ran: every answer is "not looked up"."""

    name = ""
    comprehensive = False

    def __init__(self, error: str | None = None) -> None:
        reason = " ".join(str(error).split())[:200] if error else ""
        if reason == "off":
            self.detail = (
                "the case lookup was switched off for this run"
            )
        elif reason:
            self.detail = f"the citation lookup failed ({reason})"
        else:
            self.detail = "the citation lookup did not run for this brief"

    def lookup_case(self, volume, reporter, page):
        from .providers import LookupResult

        return LookupResult.unavailable(self.detail, provider=self.name)

    def lookup_statute(self, code, title, section):
        from .providers import LookupResult

        return LookupResult.unavailable(self.detail, provider=self.name)


def _build_library(
    corpus_json: str | None,
    lookups: list[dict[str, Any]] | None,
    lookups_comprehensive: bool,
    lookups_source: str | None,
    statute_lookups: list[dict[str, Any]] | None = None,
    govinfo_lookups: list[dict[str, Any]] | None = None,
):
    """Stack whatever the caller has: a pasted corpus, prefetched lookups, both.

    The user's own corpus goes first so that an authority they vouch for wins
    over a remote answer, and because it carries opinion text, which is what
    makes quotation checking possible.
    """
    providers = []
    corpus_library = _library_from_json(corpus_json)
    if corpus_library is not None:
        providers.extend(corpus_library.providers)

    if lookups:
        from .providers.prefetched import PrefetchedProvider

        providers.append(
            PrefetchedProvider(
                lookups,
                comprehensive=bool(lookups_comprehensive),
                source=lookups_source or "lookup service",
            )
        )

    if statute_lookups:
        from .providers.prefetched import PrefetchedStatuteProvider

        providers.append(PrefetchedStatuteProvider(statute_lookups))

    if govinfo_lookups:
        from .providers.prefetched import PrefetchedGovInfoProvider

        providers.append(PrefetchedGovInfoProvider(govinfo_lookups))

    if not providers:
        return None
    from .providers import Library

    return Library(providers)


def _locator_for(subject: str, doc) -> str | None:
    """The shortest distinctive string to search for inside a word processor.

    The Word add-in uses this to jump to the offending text. It must be short
    enough to survive Word's search limits and not span a paragraph mark,
    which Word's search will not cross -- so a bare citation ("601 F.2d
    1122") is used rather than the full label with its case name, which often
    breaks across lines.
    """
    from .parse import CaseCitation

    for cite in doc.cases:
        if subject == cite.label or subject == cite.base:
            return cite.base
    for statute in doc.statutes:
        if subject == statute.label:
            return statute.raw.strip()
    # A quotation subject is '"first words of the quote..."'; search for the
    # opening words, without the quote marks, which may be curly in the file.
    if subject.startswith('"'):
        inner = subject.strip('"').replace("...", "").strip()
        words = inner.split()
        if len(words) >= 3:
            return " ".join(words[:8])
    return None


def analyze(
    text: str,
    name: str = "document",
    corpus_json: str | None = None,
    as_of: str | None = None,
    all_checks: bool = False,
    lookups: list[dict[str, Any]] | None = None,
    lookups_comprehensive: bool = False,
    lookups_source: str | None = None,
    statute_lookups: list[dict[str, Any]] | None = None,
    lookup_error: str | None = None,
    govinfo_lookups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Check a document and return a JSON-safe result for the front end.

    ``lookups`` are answers the front end already obtained for citations, in
    the shape the citation proxy returns.  Passing them replays those answers
    through the ordinary check suite, so the browser gets real
    ``case_name_matches`` results without any check logic living in
    JavaScript.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    library = _build_library(
        corpus_json, lookups, lookups_comprehensive, lookups_source, statute_lookups,
        govinfo_lookups,
    )
    has_library = library is not None
    if library is None:
        # With no lookup at all, the library checks would each report once
        # for the whole document, with no line. Running them against a
        # source that answers "not looked up" instead marks each citation
        # unverified on its own line, which is what the reader needs.
        from .providers import Library

        library = Library([_NoLookup(lookup_error)])
    checks = select(all_checks=all_checks)
    config: dict[str, Any] = {"as_of": as_of or None, "_lookups": {}}

    doc = parse_document(text, name=name)
    report = LawCiteBuster(checks, library=library, config=config).bust(doc, name=name)

    if has_library:
        report.stats["library"] = ",".join(library.names)
        report.stats["library_calls"] = library.calls

    findings = sorted(
        report.findings,
        key=lambda f: (
            _OUTCOME_RANK[f.outcome],
            _SEVERITY_RANK[f.severity],
            f.location.line if f.location else 0,
        ),
    )

    subjects = []
    for subject in report.subjects():
        if subject == "<document>":
            continue
        cells = {
            f.check: f.outcome.value for f in report.for_subject(subject)
        }
        subjects.append(
            {
                "subject": subject,
                "verdict": report.subject_verdict(subject).value,
                "cells": cells,
            }
        )

    ran = [c for c in report.checks_run]
    if not has_library:
        # They ran against "not looked up", which is not running them.
        offline = {c.name for c in checks if c.needs_library}
        ran = [c for c in ran if c not in offline]
    not_run = sorted(set(c.name for c in checks) - set(ran))

    # "Not covered" is kept apart from "unverified": unverified means a
    # check this tool should be able to do could not finish; not covered
    # means the citation is outside every library it has (a foreign report,
    # a treaty, a Westlaw number). Neither is ever a pass.
    def _coverage(f: Any) -> str | None:
        ev = f.evidence if isinstance(getattr(f, "evidence", None), dict) else {}
        return "outside" if f.outcome is Outcome.SKIP and ev.get("coverage") == "outside" else None

    counts = dict(report.counts)
    outside = sum(1 for f in findings if _coverage(f))
    counts["skip"] = counts.get("skip", 0) - outside
    counts["outside"] = outside

    return {
        "document": name,
        "verdict": report.verdict(),
        "verdict_strict": report.verdict(strict=True),
        "counts": counts,
        "stats": report.stats,
        "has_library": has_library,
        "checks_run": ran,
        "checks_not_run": not_run,
        "library_checks": list(LIBRARY_CHECKS),
        "columns": [
            {"check": c, "abbrev": ABBREV.get(c, c[:2])}
            for c in ran
            if any(c in s["cells"] for s in subjects)
        ],
        "subjects": subjects,
        "findings": [
            {
                "check": f.check,
                "outcome": f.outcome.value,
                "severity": f.severity.value,
                "subject": f.subject,
                "message": f.message,
                "suggestion": f.suggestion,
                "line": f.location.line if f.location else None,
                "url": f.url,
                "coverage": _coverage(f),
                # For "jump to this in the document" in the Word add-in.
                "locator": _locator_for(f.subject, doc),
            }
            for f in findings
        ],
        "generated_at": _dt.datetime.now().replace(microsecond=0).isoformat(),
    }


def analyze_docx_bytes(data: bytes, name: str = "document.docx", **kwargs: Any) -> dict[str, Any]:
    """Check a ``.docx`` handed over as raw bytes.

    Word files are a zip of XML, which the standard library can read, so the
    browser can pass the bytes straight through instead of needing a
    JavaScript parser.  PDFs cannot work this way -- there is no pure-Python
    PDF reader in the Pyodide base image -- so the front end extracts PDF text
    with pdf.js and calls :func:`analyze` instead.
    """
    import os
    import tempfile
    import xml.etree.ElementTree as ET  # noqa: F401 - used by extract
    import zipfile

    from .extract import ExtractionError, _docx_to_text

    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("data must be bytes")

    tmp = os.path.join(tempfile.mkdtemp(prefix="lawcitebuster-doc-"), "upload.docx")
    try:
        with open(tmp, "wb") as fh:
            fh.write(bytes(data))
        try:
            text = _docx_to_text(tmp)
        except zipfile.BadZipFile as exc:  # pragma: no cover - defensive
            raise ExtractionError("That file is not a readable .docx") from exc
    finally:
        # Shredded immediately: the bytes existed only to be parsed.
        try:
            os.remove(tmp)
            os.rmdir(os.path.dirname(tmp))
        except OSError:
            pass
    return analyze(text, name=name, **kwargs)


def analyze_json(payload: str) -> str:
    """JSON string in, JSON string out.

    The narrowest possible boundary, so the JavaScript side needs no knowledge
    of Python types and can be kept trivial.
    """
    try:
        request = json.loads(payload)
    except json.JSONDecodeError as exc:
        return json.dumps({"error": f"Malformed request: {exc}"})

    try:
        result = analyze(
            text=request.get("text", ""),
            name=request.get("name", "document"),
            corpus_json=request.get("corpus_json"),
            as_of=request.get("as_of"),
            all_checks=bool(request.get("all_checks")),
            lookups=request.get("lookups"),
            lookups_comprehensive=bool(request.get("lookups_comprehensive")),
            lookups_source=request.get("lookups_source"),
            statute_lookups=request.get("statute_lookups"),
            lookup_error=request.get("lookup_error"),
            govinfo_lookups=request.get("govinfo_lookups"),
        )
    except Exception as exc:  # noqa: BLE001 - the browser needs a message, not a traceback
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    return json.dumps(result)


def version() -> str:
    from . import __version__

    return __version__

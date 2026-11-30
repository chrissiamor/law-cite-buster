"""Rendering: the matrix table, a findings list, JSON, and markdown.

The default view is PoseBusters' matrix: one row per subject, one column per
check, so a whole document's citations can be scanned at once.  The findings
view is the one to read when something is wrong.
"""

from __future__ import annotations

import json
import shutil
from typing import Iterable

from .core import Outcome, Report, Severity

_GLYPH = {
    Outcome.PASS: "+",
    Outcome.FAIL: "X",
    Outcome.WARN: "!",
    Outcome.SKIP: "?",
}

_ANSI = {
    Outcome.PASS: "\033[32m",
    Outcome.FAIL: "\033[31;1m",
    Outcome.WARN: "\033[33m",
    Outcome.SKIP: "\033[90m",
}
_RESET = "\033[0m"
_BOLD = "\033[1m"

_VERDICT_COLOR = {
    "CLEAN": "\033[32;1m",
    "QUESTIONABLE": "\033[33;1m",
    "UNVERIFIED": "\033[90;1m",
    "BUSTED": "\033[31;1m",
}


def _c(text: str, color: str, enable: bool) -> str:
    return f"{color}{text}{_RESET}" if enable else text


def _truncate(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= width:
        return text
    return text[: max(1, width - 3)] + "..."


def render_matrix(report: Report, color: bool = True, max_width: int | None = None) -> str:
    """One row per subject, one column per check."""
    checks = [c for c in report.checks_run]
    # Keep column order stable and drop checks that produced nothing.
    used = {f.check for f in report.findings}
    checks = [c for c in checks if c in used]
    subjects = [s for s in report.subjects() if s != "<document>"]
    if not subjects or not checks:
        return "(nothing to tabulate)"

    width = max_width or shutil.get_terminal_size((100, 24)).columns
    label_width = max(18, min(52, width - (len(checks) * 2 + 8)))

    header_rows: list[list[str]] = []
    abbrevs = [_abbrev(c) for c in checks]
    header_rows.append([" " * label_width, *abbrevs])

    lines: list[str] = []
    lines.append(
        _c(" " * label_width + " " + " ".join(a for a in abbrevs), _BOLD, color)
    )
    legend = "  ".join(f"{_abbrev(c)}={c}" for c in checks)

    index = {(f.subject, f.check): f for f in report.findings}
    for subject in subjects:
        cells = []
        for check in checks:
            finding = index.get((subject, check))
            if finding is None:
                cells.append(_c(".", "\033[90m", color))
            else:
                cells.append(_c(_GLYPH[finding.outcome], _ANSI[finding.outcome], color))
        verdict = report.subject_verdict(subject)
        label = _truncate(subject, label_width).ljust(label_width)
        lines.append(_c(label, _ANSI[verdict], color) + " " + " ".join(cells))

    lines.append("")
    lines.append("columns: " + legend)
    return "\n".join(lines)


def _abbrev(check: str) -> str:
    """Two-letter column header, kept unique across the suite."""
    table = {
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
        "negative_treatment": "NT",
        "quote_attributed": "qa",
        "quote_supported": "QS",
        "cross_refs_resolve": "xr",
        "definitions_unique": "du",
        "defined_terms_used": "tu",
        "quoted_terms_defined": "td",
        "authority_version": "av",
        "authority_predates_document": "pd",
    }
    return table.get(check, check[:2])


def render_findings(
    report: Report,
    color: bool = True,
    show: Iterable[Outcome] = (Outcome.FAIL, Outcome.WARN, Outcome.SKIP),
    limit: int | None = None,
) -> str:
    """The actionable list, worst first."""
    order = {Outcome.FAIL: 0, Outcome.WARN: 1, Outcome.SKIP: 2, Outcome.PASS: 3}
    sev_order = {
        Severity.CRITICAL: 0,
        Severity.MAJOR: 1,
        Severity.MINOR: 2,
        Severity.ADVISORY: 3,
    }
    wanted = set(show)
    findings = [f for f in report.findings if f.outcome in wanted]
    findings.sort(
        key=lambda f: (
            order[f.outcome],
            sev_order[f.severity],
            f.location.line if f.location else 0,
        )
    )
    if limit is not None:
        findings = findings[:limit]
    if not findings:
        return "No findings."

    out: list[str] = []
    for f in findings:
        head = f"{_GLYPH[f.outcome]} {f.outcome.value.upper()}"
        where = f" line {f.location.line}" if f.location and f.location.line else ""
        out.append(
            _c(f"{head} [{f.check}] {f.severity.value}{where}", _ANSI[f.outcome], color)
        )
        out.append(f"    subject: {_truncate(f.subject, 100)}")
        out.append(f"    {f.message}")
        if f.suggestion:
            out.append(_c(f"    -> {f.suggestion}", "\033[36m", color))
        out.append("")
    return "\n".join(out).rstrip()


def render_summary(report: Report, color: bool = True, strict: bool = False) -> str:
    verdict = report.verdict(strict=strict)
    counts = report.counts
    stats = report.stats
    head = _c(f"{verdict}", _VERDICT_COLOR.get(verdict, ""), color)

    lines = [
        f"{report.document}: {head}",
        (
            f"  {counts['pass']} passed, {counts['fail']} failed, "
            f"{counts['warn']} warnings, {counts['skip']} unverified"
        ),
    ]
    bits = []
    if stats.get("case_citations") is not None:
        bits.append(f"{stats['case_citations']} case cites")
    if stats.get("statute_citations"):
        bits.append(f"{stats['statute_citations']} statute cites")
    if stats.get("quotations"):
        bits.append(f"{stats['quotations']} quotations")
    if stats.get("defined_terms"):
        bits.append(f"{stats['defined_terms']} defined terms")
    if bits:
        lines.append("  parsed: " + ", ".join(bits))
    if stats.get("library"):
        lines.append(
            f"  library: {stats['library']} ({stats.get('library_calls', 0)} lookups)"
        )
    else:
        lines.append(
            "  library: none configured -- existence, quotations and treatment "
            "were NOT checked"
        )
    if report.checks_skipped:
        lines.append(f"  checks not run: {len(report.checks_skipped)}")
    lines.append(f"  {report.duration_s:.2f}s")
    return "\n".join(lines)


def render_json(report: Report, indent: int = 2) -> str:
    return json.dumps(report.to_dict(), indent=indent, ensure_ascii=False)


def render_markdown(report: Report, strict: bool = False) -> str:
    """A report to paste into a memo or attach to a review."""
    counts = report.counts
    out = [
        f"# Law-Cite-Buster report: {report.document}",
        "",
        f"**Verdict: {report.verdict(strict=strict)}** -- "
        f"{counts['pass']} passed, {counts['fail']} failed, "
        f"{counts['warn']} warnings, {counts['skip']} unverified.",
        "",
    ]
    if not report.stats.get("library"):
        out += [
            "> No law library was configured for this run. Citation existence, "
            "quotation accuracy and subsequent treatment were **not** checked.",
            "",
        ]

    for outcome, title in (
        (Outcome.FAIL, "Failures"),
        (Outcome.WARN, "Warnings"),
        (Outcome.SKIP, "Unverified"),
    ):
        group = report.by_outcome(outcome)
        if not group:
            continue
        out += [f"## {title} ({len(group)})", ""]
        for f in group:
            where = f" (line {f.location.line})" if f.location and f.location.line else ""
            out.append(f"- **{f.subject}**{where} -- {f.message}")
            if f.suggestion:
                out.append(f"  - {f.suggestion}")
        out.append("")

    out += [
        "## Checks run",
        "",
        ", ".join(report.checks_run) or "none",
        "",
        "---",
        "",
        "Law-Cite-Buster checks mechanical properties of citations, quotations and "
        "internal references. It does not assess whether an authority supports "
        "the proposition it is cited for. A clean report is not a substitute "
        "for reading the cases.",
    ]
    return "\n".join(out)

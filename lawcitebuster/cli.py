"""Command line interface.

    lawcitebuster brief.docx --corpus ./library
    lawcitebuster brief.docx --courtlistener --cache .lawcitebuster-cache.json
    lawcitebuster contract.md --group internal --format findings
    lawcitebuster *.docx --format json > report.json
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Sequence

from . import __version__
from .checks import ALL_CHECKS, GROUPS, select
from .core import LawCiteBuster, Outcome
from .extract import ExtractionError, read_text
from .parse import parse_document
from .providers import build_library
from .report import (
    render_findings,
    render_json,
    render_markdown,
    render_matrix,
    render_summary,
)

EPILOG = """\
exit codes:
  0  clean
  1  warnings, or (with --strict) unverified citations
  2  at least one check failed
  3  the run could not be completed

Law-Cite-Buster checks mechanical properties: whether a reporter exists, whether an
authority is in the library, whether quoted words appear in the opinion,
whether cross-references resolve. It does not and cannot check whether an
authority supports the proposition it is cited for. Without --corpus,
--courtlistener or --ecfr it cannot check existence or quotations at all, and
says so rather than reporting a clean document.
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lawcitebuster",
        description="Plausibility and fact checks for legal documents.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("paths", nargs="*", help="documents to check ('-' for stdin)")
    p.add_argument("--version", action="version", version=f"lawcitebuster {__version__}")

    lib = p.add_argument_group("law libraries")
    lib.add_argument(
        "--corpus",
        metavar="PATH",
        help="local law library: a JSON/JSONL file or a directory of them",
    )
    lib.add_argument(
        "--courtlistener",
        action="store_true",
        help="verify case citations against CourtListener (needs network)",
    )
    lib.add_argument(
        "--cl-token",
        metavar="TOKEN",
        default=os.environ.get("COURTLISTENER_TOKEN"),
        help="CourtListener API token (default: $COURTLISTENER_TOKEN)",
    )
    lib.add_argument(
        "--ecfr",
        action="store_true",
        help="verify C.F.R. citations against the eCFR (needs network)",
    )
    lib.add_argument(
        "--cache",
        metavar="PATH",
        help="cache lookups to this JSON file, for reproducible reruns",
    )

    sel = p.add_argument_group("check selection")
    sel.add_argument(
        "--only",
        metavar="CHECK",
        action="append",
        default=[],
        help="run only this check (repeatable)",
    )
    sel.add_argument(
        "--skip",
        metavar="CHECK",
        action="append",
        default=[],
        help="skip this check (repeatable)",
    )
    sel.add_argument(
        "--group",
        metavar="GROUP",
        action="append",
        default=[],
        choices=list(GROUPS),
        help=f"run only these groups: {', '.join(GROUPS)} (repeatable)",
    )
    sel.add_argument(
        "--all", action="store_true", help="include checks that are off by default"
    )
    sel.add_argument(
        "--list-checks", action="store_true", help="list every check and exit"
    )

    out = p.add_argument_group("output")
    out.add_argument(
        "--format",
        choices=("full", "table", "findings", "json", "markdown"),
        default="full",
        help="output style (default: full)",
    )
    out.add_argument(
        "--strict",
        action="store_true",
        help="treat unverified citations as a problem (exit 1)",
    )
    out.add_argument(
        "--show-passed", action="store_true", help="include passing checks in findings"
    )
    out.add_argument("--limit", type=int, default=None, help="cap findings shown")
    out.add_argument("--no-color", action="store_true", help="disable ANSI color")
    out.add_argument("--quiet", "-q", action="store_true", help="summary lines only")

    tune = p.add_argument_group("tuning")
    tune.add_argument(
        "--as-of",
        metavar="YYYY-MM-DD",
        help="the date the document speaks as of, for version checks",
    )
    tune.add_argument(
        "--name-threshold",
        type=float,
        default=0.82,
        help="case-name similarity required to count as a match (default 0.82)",
    )
    tune.add_argument(
        "--misquote-ratio",
        type=float,
        default=0.85,
        help="similarity above which a quote is 'close' rather than absent",
    )
    tune.add_argument(
        "--quote-min-words",
        type=int,
        default=4,
        help="shortest quotation to verify (default 4 words)",
    )
    return p


def _list_checks() -> str:
    lines = [f"{'check':<30} {'group':<10} {'severity':<9} library  description"]
    for c in sorted(ALL_CHECKS, key=lambda c: (c.group, c.name)):
        flag = "yes" if c.needs_library else "no"
        default = "" if c.enabled_by_default else "  [off by default]"
        lines.append(
            f"{c.name:<30} {c.group:<10} {c.severity.value:<9} {flag:<8} "
            f"{c.description}{default}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_checks:
        print(_list_checks())
        return 0
    if not args.paths:
        parser.print_usage()
        print("lawcitebuster: no documents given", file=sys.stderr)
        return 3

    color = not args.no_color and sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

    try:
        checks = select(
            include=args.only or None,
            exclude=args.skip or None,
            groups=args.group or None,
            all_checks=args.all,
        )
    except ValueError as exc:
        print(f"lawcitebuster: {exc}", file=sys.stderr)
        return 3
    if not checks:
        print("lawcitebuster: the selection left no checks to run", file=sys.stderr)
        return 3

    try:
        library = build_library(
            corpus=args.corpus,
            courtlistener=args.courtlistener,
            courtlistener_token=args.cl_token,
            ecfr=args.ecfr,
            cache_path=args.cache,
            ecfr_compare_as_of=args.as_of,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"lawcitebuster: {exc}", file=sys.stderr)
        return 3

    config = {
        "as_of": args.as_of,
        "name_threshold": args.name_threshold,
        "misquote_ratio": args.misquote_ratio,
        "quote_min_words": args.quote_min_words,
    }

    needs_library = [c.name for c in checks if c.needs_library]
    if library is None and needs_library and not args.quiet:
        print(
            "lawcitebuster: no law library configured, so these checks cannot run: "
            + ", ".join(needs_library)
            + "\n          pass --corpus PATH, --courtlistener or --ecfr.\n",
            file=sys.stderr,
        )

    reports = []
    worst = 0
    json_payloads = []

    for path in args.paths:
        # One library per run so the cache and rate limiter are shared.
        config["_lookups"] = {}
        buster = LawCiteBuster(checks, library=library, config=dict(config))
        try:
            text, label = read_text(path)
        except ExtractionError as exc:
            print(f"lawcitebuster: {path}: {exc}", file=sys.stderr)
            worst = max(worst, 3)
            continue

        doc = parse_document(text, name=label)

        # The eCFR comparison date is the date the document speaks as of, which
        # is only known after parsing. Fall back to the document's own date so
        # amendment detection works without the user supplying --as-of.
        if library is not None and args.as_of is None and doc.date is not None:
            for provider in library.providers:
                if getattr(provider, "name", "") == "ecfr" and not getattr(
                    provider, "compare_as_of", None
                ):
                    provider.compare_as_of = doc.date.isoformat()

        report = buster.bust(doc, name=label)
        if library is not None:
            report.stats["library"] = ",".join(library.names)
            report.stats["library_calls"] = library.calls
        reports.append(report)
        worst = max(worst, report.exit_code(strict=args.strict))

        if args.format == "json":
            json_payloads.append(report.to_dict())
            continue

        if args.format == "markdown":
            print(render_markdown(report, strict=args.strict))
            print()
            continue

        print(render_summary(report, color=color, strict=args.strict))
        if args.quiet:
            print()
            continue

        if args.format in ("full", "table"):
            print()
            print(render_matrix(report, color=color))
        if args.format in ("full", "findings"):
            show = (
                (Outcome.FAIL, Outcome.WARN, Outcome.SKIP, Outcome.PASS)
                if args.show_passed
                else (Outcome.FAIL, Outcome.WARN, Outcome.SKIP)
            )
            body = render_findings(report, color=color, show=show, limit=args.limit)
            if body != "No findings.":
                print()
                print(body)
        print()

    if args.format == "json":
        import json

        payload = json_payloads[0] if len(json_payloads) == 1 else json_payloads
        print(json.dumps(payload, indent=2, ensure_ascii=False))

    if library is not None and getattr(library, "cache", None) is not None:
        library.cache.flush()
    if library is not None and library.errors and not args.quiet:
        print(
            "lawcitebuster: library issues during this run:\n  "
            + "\n  ".join(dict.fromkeys(library.errors)),
            file=sys.stderr,
        )

    return worst


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

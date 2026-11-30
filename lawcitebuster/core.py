"""Core data model and runner for Law-Cite-Buster.

The design deliberately mirrors PoseBusters: a document is run through a
battery of independent, cheap, deterministic checks, each of which returns a
pass/fail verdict for one subject (a citation, a quotation, a defined term).

The one structural difference from PoseBusters is the ``SKIP`` outcome.  A
bond length is always checkable; a citation is only checkable if a law library
can be reached.  Reporting an unverifiable citation as "valid" would be the
single most dangerous thing this package could do, so "not verified" is a
first-class outcome that never counts as a pass.
"""

from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence


class Outcome(enum.Enum):
    """Verdict of a single check on a single subject."""

    PASS = "pass"
    FAIL = "fail"
    WARN = "warn"
    SKIP = "skip"

    @property
    def ok(self) -> bool:
        """True only for outcomes that are affirmatively fine.

        ``SKIP`` is not ok and not a failure: it is an absence of evidence.
        """
        return self is Outcome.PASS

    @property
    def symbol(self) -> str:
        return {"pass": "+", "fail": "X", "warn": "!", "skip": "?"}[self.value]


class Severity(enum.Enum):
    """How much a failure of this check should matter to a human."""

    CRITICAL = "critical"  # document is unfit to file / unsafe to rely on
    MAJOR = "major"
    MINOR = "minor"
    ADVISORY = "advisory"  # heuristic; expected to produce some noise


@dataclass(frozen=True)
class Location:
    """Where in the source document a subject was found."""

    line: int
    col: int = 0
    span: tuple[int, int] | None = None

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"line {self.line}" + (f", col {self.col}" if self.col else "")


@dataclass
class Finding:
    """One check applied to one subject."""

    check: str
    outcome: Outcome
    subject: str
    message: str
    severity: Severity = Severity.MAJOR
    location: Location | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    suggestion: str | None = None
    #: A free public URL for the subject, filled in from CiteURL when it is
    #: installed, so a reader can go straight to the authority being flagged.
    url: str | None = None

    @property
    def is_actionable(self) -> bool:
        return self.outcome in (Outcome.FAIL, Outcome.WARN)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "outcome": self.outcome.value,
            "severity": self.severity.value,
            "subject": self.subject,
            "message": self.message,
            "line": self.location.line if self.location else None,
            "evidence": self.evidence,
            "suggestion": self.suggestion,
            "url": self.url,
        }


@dataclass
class Check:
    """Metadata wrapper around a check function.

    A check function takes the parsed document and a :class:`CheckContext` and
    yields :class:`Finding` objects.  Checks must be side-effect free apart
    from provider lookups, and must never raise: the runner converts an
    exception into a ``SKIP`` so one broken backend cannot silently drop the
    rest of the report.
    """

    name: str
    description: str
    fn: Callable[[Any, "CheckContext"], Iterable[Finding]]
    severity: Severity = Severity.MAJOR
    needs_library: bool = False
    group: str = "general"
    enabled_by_default: bool = True


@dataclass
class CheckContext:
    """Everything a check needs besides the document itself."""

    library: Any = None  # providers.Library | None
    config: dict[str, Any] = field(default_factory=dict)
    as_of: str | None = None  # ISO date the document speaks as of

    def opt(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)


@dataclass
class Report:
    """Result of busting one document."""

    document: str
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)
    checks_skipped: dict[str, str] = field(default_factory=dict)
    duration_s: float = 0.0
    stats: dict[str, Any] = field(default_factory=dict)

    # -- aggregation ----------------------------------------------------
    def by_outcome(self, outcome: Outcome) -> list[Finding]:
        return [f for f in self.findings if f.outcome is outcome]

    @property
    def failures(self) -> list[Finding]:
        return self.by_outcome(Outcome.FAIL)

    @property
    def warnings(self) -> list[Finding]:
        return self.by_outcome(Outcome.WARN)

    @property
    def unverified(self) -> list[Finding]:
        return self.by_outcome(Outcome.SKIP)

    @property
    def counts(self) -> dict[str, int]:
        return {o.value: len(self.by_outcome(o)) for o in Outcome}

    def subjects(self) -> list[str]:
        """Distinct subjects in first-seen order."""
        seen: dict[str, None] = {}
        for f in self.findings:
            seen.setdefault(f.subject, None)
        return list(seen)

    def for_subject(self, subject: str) -> list[Finding]:
        return [f for f in self.findings if f.subject == subject]

    def subject_verdict(self, subject: str) -> Outcome:
        """Worst outcome for a subject, in the order FAIL > WARN > SKIP > PASS."""
        outcomes = {f.outcome for f in self.for_subject(subject)}
        for o in (Outcome.FAIL, Outcome.WARN, Outcome.SKIP):
            if o in outcomes:
                return o
        return Outcome.PASS

    # -- top-line verdict ----------------------------------------------
    @property
    def busted(self) -> bool:
        """True if any check failed outright."""
        return bool(self.failures)

    def verdict(self, strict: bool = False) -> str:
        """Human-readable top-line verdict.

        With ``strict=True`` an unverified citation is treated as a problem,
        which is the right default when the document is about to be filed.
        """
        if self.failures:
            return "BUSTED"
        if self.warnings:
            return "QUESTIONABLE"
        if strict and self.unverified:
            return "UNVERIFIED"
        return "CLEAN"

    def exit_code(self, strict: bool = False) -> int:
        return {"BUSTED": 2, "QUESTIONABLE": 1, "UNVERIFIED": 1, "CLEAN": 0}[
            self.verdict(strict=strict)
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "document": self.document,
            "verdict": self.verdict(),
            "counts": self.counts,
            "stats": self.stats,
            "checks_run": self.checks_run,
            "checks_skipped": self.checks_skipped,
            "duration_s": round(self.duration_s, 3),
            "findings": [f.to_dict() for f in self.findings],
        }


class LawCiteBuster:
    """Runs a battery of checks over a parsed document."""

    def __init__(
        self,
        checks: Sequence[Check],
        library: Any = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.checks = list(checks)
        self.library = library
        self.config = dict(config or {})

    def bust(self, document: Any, name: str | None = None) -> Report:
        started = time.perf_counter()
        ctx = CheckContext(
            library=self.library,
            config=self.config,
            as_of=self.config.get("as_of"),
        )
        report = Report(document=name or getattr(document, "name", "<document>"))

        for check in self.checks:
            if check.needs_library and self.library is None:
                report.checks_skipped[check.name] = "no law library configured"
                report.findings.append(
                    Finding(
                        check=check.name,
                        outcome=Outcome.SKIP,
                        subject="<document>",
                        message=(
                            "Not run: no law library configured, so this check "
                            "could not be performed."
                        ),
                        severity=check.severity,
                    )
                )
                continue
            try:
                produced = list(check.fn(document, ctx))
            except Exception as exc:  # noqa: BLE001 - a backend must not kill the run
                report.checks_skipped[check.name] = f"{type(exc).__name__}: {exc}"
                report.findings.append(
                    Finding(
                        check=check.name,
                        outcome=Outcome.SKIP,
                        subject="<document>",
                        message=f"Check errored and was not completed: {exc}",
                        severity=check.severity,
                    )
                )
                continue

            report.checks_run.append(check.name)
            for finding in produced:
                # A check may leave severity unset; inherit the check's.
                if finding.severity is Severity.MAJOR and check.severity is not Severity.MAJOR:
                    finding.severity = check.severity
                report.findings.append(finding)

        self._annotate_urls(document, report)
        report.duration_s = time.perf_counter() - started
        report.stats.update(getattr(document, "stats", {}) or {})
        return report

    @staticmethod
    def _annotate_urls(document: Any, report: Report) -> None:
        """Attach a free public URL to each finding, when CiteURL is installed.

        Done once in the runner rather than in each check: every check sets
        ``subject`` from a citation's label, so one pass over the document's
        citations covers the whole report. A missing link is never an error --
        it is a convenience for the reader, so any failure here is swallowed.
        """
        try:
            from .integrations import citeurl_available, url_for

            if not citeurl_available():
                return

            # Map the subject strings checks use back to a bare citation.
            lookup: dict[str, str] = {}
            for cite in list(getattr(document, "cases", []) or []):
                bare = getattr(cite, "base", None)
                if not bare:
                    continue
                lookup.setdefault(getattr(cite, "label", bare), bare)
                lookup.setdefault(bare, bare)
            for statute in list(getattr(document, "statutes", []) or []):
                label = getattr(statute, "label", None)
                if label:
                    lookup.setdefault(label, label)

            resolved: dict[str, str | None] = {}
            for finding in report.findings:
                bare = lookup.get(finding.subject)
                if not bare:
                    continue
                if bare not in resolved:
                    resolved[bare] = url_for(bare)
                finding.url = resolved[bare]
        except Exception:  # noqa: BLE001 - links must never break a run
            return

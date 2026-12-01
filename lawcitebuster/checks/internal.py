"""Internal consistency checks: no library needed, no network needed.

These are aimed at transactional documents rather than briefs.  A contract
cannot be checked against the law for correctness, but it can be checked
against itself: every cross-reference should resolve, every defined term
should be defined once and then used, and every capitalized term of art should
have a definition.  These are the errors that survive proofreading and that
generated drafts produce in volume.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterator

from ..core import Check, CheckContext, Finding, Location, Outcome, Severity
from ..parse import Document
from ..textutil import normalize

_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"}


def check_cross_refs_resolve(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Does every internal cross-reference point at something that exists?

    Only runs for a reference kind the document actually labels.  A brief that
    says "Section 2" without numbered headings is not broken, so firing there
    would be noise; the check reports SKIP instead.
    """
    kinds = {ref.kind for ref in doc.cross_refs}
    for kind in sorted(kinds):
        if kind == "note":
            continue  # footnote numbering is not recoverable from plain text
        labels = doc.anchor_labels(kind)
        refs = [r for r in doc.cross_refs if r.kind == kind]
        if not labels:
            lines = sorted({r.line for r in refs if r.line})
            where = ""
            if lines:
                shown = ", ".join(str(n) for n in lines[:12])
                more = f" and {len(lines) - 12} more" if len(lines) > 12 else ""
                where = f" on line{'s' if len(lines) > 1 else ''} {shown}{more}"
            yield Finding(
                check="cross_refs_resolve",
                outcome=Outcome.SKIP,
                subject=f"{kind} references",
                message=(
                    f"{len(refs)} {kind} reference(s) found{where}, but the "
                    f"document has no labeled {kind} headings to resolve them "
                    "against."
                ),
                severity=Severity.MINOR,
                location=Location(line=lines[0]) if lines else None,
            )
            continue

        for ref in refs:
            target = ref.target
            if target in labels:
                yield Finding(
                    check="cross_refs_resolve",
                    outcome=Outcome.PASS,
                    subject=f"{ref.raw}",
                    message=f"Resolves to a labeled {kind}.",
                    location=Location(line=ref.line),
                )
                continue
            # A reference to 4.2(a) resolves if section 4.2 exists.
            stem = re.sub(r"\([a-z0-9]+\)$", "", target)
            if stem in labels:
                yield Finding(
                    check="cross_refs_resolve",
                    outcome=Outcome.PASS,
                    subject=f"{ref.raw}",
                    message=f"Resolves to {kind} {stem}.",
                    location=Location(line=ref.line),
                )
                continue
            yield Finding(
                check="cross_refs_resolve",
                outcome=Outcome.FAIL,
                subject=f"{ref.raw} (line {ref.line})",
                message=(
                    f"References {kind} {target}, which this document does not "
                    f"contain. Labelled {kind}s: "
                    f"{', '.join(sorted(labels)[:12]) or 'none'}."
                ),
                severity=Severity.MAJOR,
                location=Location(line=ref.line),
                evidence={"target": target, "available": sorted(labels)[:40]},
            )


def check_definitions_unique(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is each term defined exactly once?"""
    groups: dict[str, list] = defaultdict(list)
    for term in doc.defined_terms:
        groups[term.term.lower()].append(term)

    for key, group in groups.items():
        first = group[0]
        if len(group) == 1:
            yield Finding(
                check="definitions_unique",
                outcome=Outcome.PASS,
                subject=f'"{first.term}"',
                message="Defined once.",
                location=Location(line=first.line),
            )
            continue

        bodies = {normalize(t.definition)[:120] for t in group if t.definition}
        lines = [t.line for t in group]
        if len(bodies) > 1:
            yield Finding(
                check="definitions_unique",
                outcome=Outcome.FAIL,
                subject=f'"{first.term}"',
                message=(
                    f"Defined {len(group)} times with differing text, at lines "
                    f"{', '.join(str(n) for n in lines)}."
                ),
                severity=Severity.MAJOR,
                location=Location(line=first.line),
                evidence={"lines": lines, "definitions": sorted(bodies)},
            )
        else:
            yield Finding(
                check="definitions_unique",
                outcome=Outcome.WARN,
                subject=f'"{first.term}"',
                message=(
                    f"Defined {len(group)} times, at lines "
                    f"{', '.join(str(n) for n in lines)}."
                ),
                severity=Severity.MINOR,
                location=Location(line=first.line),
                evidence={"lines": lines},
            )


def check_defined_terms_used(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Is every defined term used somewhere after its definition?"""
    seen: set[str] = set()
    for term in doc.defined_terms:
        key = term.term.lower()
        if key in seen:
            continue
        seen.add(key)

        pattern = re.compile(
            r"(?<![\w-])" + re.escape(term.term) + r"(?![\w-])", re.IGNORECASE
        )
        uses = [
            m.start()
            for m in pattern.finditer(doc.text)
            if not (term.span.start <= m.start() < term.span.end)
        ]
        if uses:
            yield Finding(
                check="defined_terms_used",
                outcome=Outcome.PASS,
                subject=f'"{term.term}"',
                message=f"Used {len(uses)} time(s) outside its definition.",
                location=Location(line=term.line),
            )
        else:
            yield Finding(
                check="defined_terms_used",
                outcome=Outcome.WARN,
                subject=f'"{term.term}"',
                message="Defined but never used.",
                severity=Severity.MINOR,
                location=Location(line=term.line),
                suggestion="Remove the definition, or use the term.",
            )


def check_quoted_terms_defined(doc: Document, ctx: CheckContext) -> Iterator[Finding]:
    """Are capitalized terms of art that look defined actually defined?

    Heuristic by nature, so it never fails -- at most it warns.  It only fires
    in documents that define terms at all, since a brief in quotation marks is
    not using the convention this check assumes.
    """
    if not doc.defined_terms:
        return
    defined = {t.term.lower() for t in doc.defined_terms}
    reported: set[str] = set()
    for candidate in doc.quoted_candidates:
        key = candidate.term.lower()
        if key in defined or key in reported:
            continue
        words = candidate.term.split()
        if len(words) == 1 and (len(candidate.term) < 4 or key in _ROMAN):
            continue
        reported.add(key)
        yield Finding(
            check="quoted_terms_defined",
            outcome=Outcome.WARN,
            subject=f'"{candidate.term}"',
            message=(
                "Written as a defined term but never defined in this document."
            ),
            severity=Severity.ADVISORY,
            location=Location(line=candidate.line),
            suggestion="Define it, or drop the quotation marks if it is not a defined term.",
        )


CHECKS: tuple[Check, ...] = (
    Check(
        name="cross_refs_resolve",
        description="Internal cross-references point at sections that exist",
        fn=check_cross_refs_resolve,
        group="internal",
    ),
    Check(
        name="definitions_unique",
        description="Each term is defined exactly once",
        fn=check_definitions_unique,
        group="internal",
    ),
    Check(
        name="defined_terms_used",
        description="Defined terms are used",
        fn=check_defined_terms_used,
        severity=Severity.MINOR,
        group="internal",
    ),
    Check(
        name="quoted_terms_defined",
        description="Capitalized terms of art have definitions",
        fn=check_quoted_terms_defined,
        severity=Severity.ADVISORY,
        group="internal",
        enabled_by_default=False,
    ),
)

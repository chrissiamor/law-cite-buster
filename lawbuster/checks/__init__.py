"""The check registry.

Checks are grouped so that a caller can run only what is relevant: ``format``
and ``internal`` need nothing, ``authority``, ``quotes`` and ``temporal`` need
a law library.
"""

from __future__ import annotations

from typing import Iterable

from ..core import Check
from . import authority, citation, courts, internal, quotes, temporal

ALL_CHECKS: tuple[Check, ...] = (
    *citation.CHECKS,
    *courts.CHECKS,
    *authority.CHECKS,
    *quotes.CHECKS,
    *internal.CHECKS,
    *temporal.CHECKS,
)

BY_NAME: dict[str, Check] = {c.name: c for c in ALL_CHECKS}

GROUPS: tuple[str, ...] = ("format", "authority", "quotes", "internal", "temporal")


def default_checks() -> tuple[Check, ...]:
    return tuple(c for c in ALL_CHECKS if c.enabled_by_default)


def select(
    include: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    groups: Iterable[str] | None = None,
    all_checks: bool = False,
) -> tuple[Check, ...]:
    """Resolve a check selection from names and group names.

    Unknown names raise, rather than being silently dropped: a typo in
    ``--only`` must not quietly reduce the battery that runs.
    """
    pool = ALL_CHECKS if (all_checks or include) else default_checks()
    chosen = list(pool)

    if groups:
        wanted = set(groups)
        unknown = wanted - set(GROUPS)
        if unknown:
            raise ValueError(
                f"unknown check group(s): {', '.join(sorted(unknown))}. "
                f"Available: {', '.join(GROUPS)}"
            )
        chosen = [c for c in chosen if c.group in wanted]

    if include:
        wanted = list(include)
        unknown = [n for n in wanted if n not in BY_NAME]
        if unknown:
            raise ValueError(
                f"unknown check(s): {', '.join(unknown)}. "
                f"Available: {', '.join(sorted(BY_NAME))}"
            )
        chosen = [BY_NAME[n] for n in wanted]

    if exclude:
        unwanted = set(exclude)
        unknown = unwanted - set(BY_NAME)
        if unknown:
            raise ValueError(
                f"unknown check(s) in exclusion: {', '.join(sorted(unknown))}"
            )
        chosen = [c for c in chosen if c.name not in unwanted]

    return tuple(chosen)


__all__ = ["ALL_CHECKS", "BY_NAME", "GROUPS", "default_checks", "select"]

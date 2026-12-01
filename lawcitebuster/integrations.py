"""Optional bridges to the third-party legal Python libraries.

Three integrations, all optional, all degrading to "not checked" rather than
to a wrong answer when the package is absent:

``courts-db`` (Free Law Project)
    Validates the court in a citation's parenthetical and reports its type
    (appellate, trial, bankruptcy), which lets the reporter/court check run
    on real data instead of hand-written regexes.

``CiteURL``
    Resolves a citation to a free public URL, so a finding can link straight
    to the authority it is complaining about.

``eyecite`` (Free Law Project)
    Better citation extraction. Bridged in ``parse.py`` rather than here.

A note on what has and has not been exercised. ``courts-db`` and ``CiteURL``
are pure Python and are covered by real tests. ``eyecite`` needs three C
extensions (``regex``, ``pyahocorasick``, ``fast-diff-match-patch``) that
could not be built in the environment this was written in, so that bridge is
written against its documented API and has never been run. It is strictly
optional and off unless the package imports.
"""

from __future__ import annotations

import collections
import json
import os
import warnings
from functools import lru_cache
from typing import Any

# ---------------------------------------------------------------------------
# courts-db
# ---------------------------------------------------------------------------


_COURTS_DATA = os.path.join(os.path.dirname(__file__), "data", "courts.json")

#: Vendored courts-db, the same arrangement reporters.json already uses.
#:
#: court_known is advertised as running with no network and no optional
#: dependency, but it only ever ran where the courts-db package happened to be
#: installed. In the browser build nothing installs it, so the check reported
#: "not checked" on every document while the page said it ran offline.
#:
#: Only the four fields the checks read are kept: citation_string, id, type and
#: name. That is 1,961 courts in 233 KB rather than 2 MB of regexes and
#: locations this package never looks at. Records with no citation_string are
#: dropped, because the index is keyed on exactly that.
@lru_cache(maxsize=1)
def _vendored_courts() -> tuple[dict[str, Any], ...]:
    try:
        with open(_COURTS_DATA, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(payload, list):
        return ()
    return tuple(entry for entry in payload if isinstance(entry, dict))


@lru_cache(maxsize=1)
def _courts_index() -> dict[str, list[dict[str, Any]]]:
    """Map Bluebook citation strings to courts-db records.

    courts-db's own ``find_court`` matches full court *names* ("Court of
    Appeals for the Ninth Circuit"), not the abbreviations that actually
    appear in citations, so it rejects "9th Cir." and every other real
    parenthetical. The records carry a ``citation_string`` field, so the
    usable index is the reverse one built here.
    """
    courts = _vendored_courts()
    if not courts:
        try:
            from courts_db import courts  # type: ignore
        except Exception:
            return {}

    index: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for court in courts:
        try:
            label = str(court.get("citation_string") or "").strip()
        except AttributeError:  # pragma: no cover - defensive
            continue
        if label:
            index[label].append(court)
    return dict(index)


def courts_db_available() -> bool:
    return bool(_courts_index())


def _normalize_court(label: str) -> str:
    return " ".join(str(label).split()).strip(" ,;")


def resolve_court(label: str) -> dict[str, Any] | None:
    """Look up a court by its citation abbreviation, or None."""
    index = _courts_index()
    if not index:
        return None
    text = _normalize_court(label)
    if not text:
        return None
    hit = index.get(text)
    if hit:
        return hit[0]
    # Tolerate spacing and dot variation the way the reporter lookup does.
    squashed = text.replace(".", "").replace(" ", "").lower()
    for candidate, records in index.items():
        if candidate.replace(".", "").replace(" ", "").lower() == squashed:
            return records[0]
    return None


def court_type(label: str) -> str | None:
    """"appellate", "trial", "bankruptcy" ... or None if unknown."""
    court = resolve_court(label)
    if not court:
        return None
    value = court.get("type")
    return str(value) if value else None


def court_count() -> int:
    return sum(len(v) for v in _courts_index().values())


# ---------------------------------------------------------------------------
# CiteURL
# ---------------------------------------------------------------------------


#: Why the CiteURL bridge is inactive, when it is. An optional integration
#: that fails silently is worse than one that is absent: it looks installed,
#: produces nothing, and gives no way to find out why. CI caught exactly that
#: -- citeurl present in the environment, the bridge reporting False, and no
#: reason recorded anywhere.
_citeurl_error: str | None = None


@lru_cache(maxsize=1)
def _citator() -> Any:
    """A CiteURL citator, or None when it is unavailable.

    Records the reason on failure rather than discarding it.
    """
    global _citeurl_error
    try:
        # CiteURL 8.x emits a SyntaxWarning from its own source on import.
        # Suppressed here rather than globally: a project that turns warnings
        # into errors should not fail because a dependency has a stray escape
        # sequence, but neither should this hide warnings from our own code.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            # The vendored copy ships with this package and needs only pyyaml,
            # so finding links work in the browser build. An installed
            # CiteURL is used only if the vendored one cannot be imported.
            try:
                from ._vendor import citeurl  # type: ignore
            except ImportError:
                import citeurl  # type: ignore
    except Exception as exc:
        _citeurl_error = f"import failed: {type(exc).__name__}: {exc}"
        return None

    try:
        return citeurl.Citator()
    except Exception as exc:
        _citeurl_error = f"Citator() failed: {type(exc).__name__}: {exc}"
        return None


def citeurl_available() -> bool:
    return _citator() is not None


def citeurl_error() -> str | None:
    """Why the CiteURL bridge is inactive, if it is."""
    _citator()  # populate the reason
    return _citeurl_error


@lru_cache(maxsize=2048)
def url_for(citation: str) -> str | None:
    """A free public URL for a citation, or None.

    Case citations resolve to CourtListener and federal statutes to Cornell's
    LII, so a reader can check a flagged citation without a subscription.
    """
    citator = _citator()
    if citator is None or not citation:
        return None
    try:
        hit = citator.cite(str(citation))
    except Exception:  # noqa: BLE001 - a link is a convenience, never required
        return None
    if hit is None:
        return None
    url = getattr(hit, "URL", None) or getattr(hit, "url", None)
    return str(url) if url else None


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------


def status() -> dict[str, Any]:
    """Which optional libraries are present, for the report header."""
    try:
        from . import reporters

        reporter_data = reporters.HAS_FULL_DATA
    except Exception:  # pragma: no cover
        reporter_data = False

    eyecite = False
    try:
        import eyecite  # type: ignore  # noqa: F401

        eyecite = True
    except Exception:
        eyecite = False

    status_map: dict[str, Any] = {
        "courts_db": courts_db_available(),
        "courts_db_entries": court_count(),
        "citeurl": citeurl_available(),
        "eyecite": eyecite,
        "reporters_db_data": reporter_data,
    }
    if not status_map["citeurl"]:
        status_map["citeurl_error"] = citeurl_error() or "not installed"
    return status_map

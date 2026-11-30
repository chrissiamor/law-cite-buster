"""On-disk cache for library lookups.

Caching matters for more than speed.  A citation report is an assertion about
the world, and a cached lookup makes that assertion reproducible and
auditable: the cache file records what the library said and when it said it.

Only conclusive results are cached.  An ``UNAVAILABLE`` result describes a
transient failure, and caching it would turn one network blip into a
permanently unverified citation.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any

from . import Authority, LookupResult, LookupStatus


def _authority_to_dict(a: Authority) -> dict[str, Any]:
    return {
        "cite": a.cite,
        "case_name": a.case_name,
        "court": a.court,
        "court_id": a.court_id,
        "year": a.year,
        "date_filed": a.date_filed,
        "first_page": a.first_page,
        "last_page": a.last_page,
        "text": a.text,
        "treatment": a.treatment,
        "parallel_cites": a.parallel_cites,
        "url": a.url,
        "source": a.source,
        "text_is_complete": a.text_is_complete,
    }


def _authority_from_dict(d: dict[str, Any]) -> Authority:
    return Authority(
        cite=d.get("cite", ""),
        case_name=d.get("case_name"),
        court=d.get("court"),
        court_id=d.get("court_id"),
        year=d.get("year"),
        date_filed=d.get("date_filed"),
        first_page=d.get("first_page"),
        last_page=d.get("last_page"),
        text=d.get("text"),
        treatment=list(d.get("treatment") or []),
        parallel_cites=list(d.get("parallel_cites") or []),
        url=d.get("url"),
        source=d.get("source", ""),
        text_is_complete=bool(d.get("text_is_complete")),
    )


class FileCache:
    """A JSON file of lookup results, keyed by normalized citation."""

    def __init__(self, path: str, ttl_days: float | None = 30.0) -> None:
        self.path = path
        self.ttl_s = None if ttl_days is None else ttl_days * 86400.0
        self._data: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if isinstance(payload, dict) and isinstance(payload.get("entries"), dict):
                self._data = payload["entries"]
        except (OSError, json.JSONDecodeError):
            self._data = {}  # a corrupt cache is not worth a crash

    def get(self, key: str) -> LookupResult | None:
        entry = self._data.get(key)
        if not entry:
            return None
        if self.ttl_s is not None and time.time() - entry.get("at", 0) > self.ttl_s:
            return None
        status = LookupStatus(entry["status"])
        authority = (
            _authority_from_dict(entry["authority"]) if entry.get("authority") else None
        )
        return LookupResult(
            status=status,
            authority=authority,
            detail=entry.get("detail", ""),
            provider=entry.get("provider", "") + " (cached)",
        )

    def set(self, key: str, result: LookupResult) -> None:
        if not result.conclusive:
            return
        self._data[key] = {
            "status": result.status.value,
            "detail": result.detail,
            "provider": result.provider,
            "at": time.time(),
            "authority": _authority_to_dict(result.authority) if result.authority else None,
        }
        self._dirty = True

    def flush(self) -> None:
        if not self._dirty:
            return
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(
                    {"version": 1, "entries": self._data}, fh, ensure_ascii=False, indent=0
                )
            os.replace(tmp, self.path)
            self._dirty = False
        except OSError:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def __len__(self) -> int:
        return len(self._data)

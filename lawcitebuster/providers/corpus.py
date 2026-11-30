"""Local law library: a directory of JSON records on disk.

This is the backend that works with no network, and the one to point at a
firm's own authority collection, a downloaded bulk export, or the set of cases
a matter actually relies on.

Accepted layouts:

* a single ``.json`` file holding a list of records, or an object with an
  ``authorities`` / ``cases`` key
* a ``.jsonl`` file, one record per line
* a directory containing any number of the above

Case record fields (only ``cite`` is required)::

    {"cite": "410 U.S. 113",
     "parallel_cites": ["93 S. Ct. 705"],
     "case_name": "Roe v. Wade",
     "court": "Supreme Court of the United States",
     "year": 1973, "date_filed": "1973-01-22",
     "first_page": 113, "last_page": 178,
     "treatment": ["overruled by Dobbs v. Jackson Women's Health Org."],
     "text": "full opinion text",
     "text_file": "opinions/roe.txt",
     "text_is_complete": true}

Statute record fields::

    {"code": "U.S.C.", "title": "42", "section": "1983", "text": "..."}

Set ``comprehensive: true`` in a ``_library.json`` manifest in the directory
only if the corpus really is complete for its jurisdiction; it controls
whether a miss is reported as a likely fabrication or merely as unverified.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Iterator

from . import Authority, LookupResult, Version, case_key, statute_key

_CITE_RE = re.compile(
    r"^\s*(?P<volume>\d{1,4})\s+(?P<reporter>.+?)\s+(?P<page>\d{1,5})\s*$"
)


class CorpusProvider:
    """A law library stored as JSON files on disk."""

    name = "corpus"

    def __init__(self, path: str, comprehensive: bool | None = None) -> None:
        self.path = path
        self._cases: dict[str, Authority] = {}
        self._statutes: dict[str, Authority] = {}
        self._manifest: dict[str, Any] = {}
        self._comprehensive_override = comprehensive
        self._load()

    # -- loading --------------------------------------------------------
    def _iter_files(self) -> Iterator[str]:
        if os.path.isfile(self.path):
            yield self.path
            return
        if not os.path.isdir(self.path):
            raise FileNotFoundError(f"law library path not found: {self.path}")
        for root, _dirs, files in os.walk(self.path):
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                if fname.endswith((".json", ".jsonl")):
                    yield os.path.join(root, fname)

    def _iter_records(self) -> Iterator[tuple[dict[str, Any], str]]:
        for fpath in self._iter_files():
            base = os.path.basename(fpath)
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    if fpath.endswith(".jsonl"):
                        for line in fh:
                            line = line.strip()
                            if line:
                                yield json.loads(line), fpath
                        continue
                    payload = json.load(fh)
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"could not read law library file {fpath}: {exc}") from exc

            if base == "_library.json" and isinstance(payload, dict):
                self._manifest.update(payload)
                continue
            if isinstance(payload, dict):
                for key in ("authorities", "cases", "records", "statutes"):
                    if isinstance(payload.get(key), list):
                        for rec in payload[key]:
                            yield rec, fpath
                        break
                else:
                    yield payload, fpath
            elif isinstance(payload, list):
                for rec in payload:
                    yield rec, fpath

    def _load(self) -> None:
        for rec, fpath in self._iter_records():
            if not isinstance(rec, dict):
                continue
            if rec.get("code") and rec.get("section"):
                self._load_statute(rec, fpath)
            elif rec.get("cite"):
                self._load_case(rec, fpath)

    def _resolve_text(self, rec: dict[str, Any], fpath: str) -> tuple[str | None, bool]:
        text = rec.get("text")
        complete = bool(rec.get("text_is_complete", bool(text)))
        ref = rec.get("text_file")
        if not text and ref:
            candidate = ref if os.path.isabs(ref) else os.path.join(
                os.path.dirname(fpath), ref
            )
            if os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                complete = bool(rec.get("text_is_complete", True))
        return text, complete

    def _load_case(self, rec: dict[str, Any], fpath: str) -> None:
        cite = str(rec["cite"]).strip()
        text, complete = self._resolve_text(rec, fpath)
        first_page = rec.get("first_page")
        parsed = _CITE_RE.match(cite)
        if first_page is None and parsed:
            first_page = int(parsed.group("page"))
        authority = Authority(
            cite=cite,
            case_name=rec.get("case_name") or rec.get("name"),
            court=rec.get("court"),
            court_id=rec.get("court_id"),
            year=rec.get("year"),
            date_filed=rec.get("date_filed"),
            first_page=first_page,
            last_page=rec.get("last_page"),
            text=text,
            treatment=list(rec.get("treatment") or []),
            parallel_cites=[str(c) for c in (rec.get("parallel_cites") or [])],
            url=rec.get("url"),
            source=self.name,
            text_is_complete=complete,
            tracks_treatment=bool(rec.get("tracks_treatment")),
            raw=rec,
        )
        if authority.year is None and authority.date_filed:
            try:
                authority.year = int(str(authority.date_filed)[:4])
            except ValueError:
                pass

        for candidate in [cite, *authority.parallel_cites]:
            m = _CITE_RE.match(str(candidate).strip())
            if m:
                key = case_key(m.group("volume"), m.group("reporter"), m.group("page"))
                self._cases.setdefault(key, authority)

    def _load_versions(self, rec: dict[str, Any], fpath: str) -> list[Version]:
        """Read a provision's amendment history, oldest first.

        Each entry may carry its text inline or in a sibling file, the same
        way the top-level record may.
        """
        out: list[Version] = []
        for entry in rec.get("versions") or []:
            if not isinstance(entry, dict):
                continue
            text = entry.get("text")
            ref = entry.get("text_file")
            if not text and ref:
                candidate = (
                    ref if os.path.isabs(ref) else os.path.join(os.path.dirname(fpath), ref)
                )
                if os.path.exists(candidate):
                    with open(candidate, "r", encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
            if not text:
                continue
            out.append(
                Version(
                    text=text,
                    effective_from=entry.get("effective_from"),
                    effective_to=entry.get("effective_to"),
                    note=entry.get("note", ""),
                )
            )
        out.sort(key=lambda v: v.effective_from or "")
        return out

    def _load_statute(self, rec: dict[str, Any], fpath: str) -> None:
        text, complete = self._resolve_text(rec, fpath)
        versions = self._load_versions(rec, fpath)
        # With a version history and no top-level text, the text currently in
        # force is the right thing to check quotations against.
        if not text and versions:
            current = next((v for v in versions if v.current), versions[-1])
            text, complete = current.text, True
        authority = Authority(
            cite=rec.get("cite")
            or f"{rec.get('title', '')} {rec['code']} § {rec['section']}".strip(),
            year=rec.get("year"),
            # Carried through so the temporal check can tell which version of
            # the provision this text is.
            date_filed=rec.get("date_filed") or rec.get("effective_date"),
            text=text,
            treatment=list(rec.get("treatment") or []),
            url=rec.get("url"),
            source=self.name,
            text_is_complete=complete,
            versions=versions,
            repealed_on=rec.get("repealed_on"),
            superseded_by=rec.get("superseded_by"),
            tracks_versions=bool(
                rec.get("tracks_versions", bool(versions or rec.get("repealed_on")))
            ),
            raw=rec,
        )
        key = statute_key(str(rec["code"]), rec.get("title"), str(rec["section"]))
        self._statutes.setdefault(key, authority)

    # -- provider interface --------------------------------------------
    @property
    def comprehensive(self) -> bool:
        if self._comprehensive_override is not None:
            return self._comprehensive_override
        return bool(self._manifest.get("comprehensive", False))

    @property
    def size(self) -> int:
        return len(self._cases) + len(self._statutes)

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        if not self._cases:
            return LookupResult.unavailable(
                "local corpus contains no case records", provider=self.name
            )
        hit = self._cases.get(case_key(volume, reporter, page))
        if hit:
            return LookupResult.hit(hit, provider=self.name)
        return LookupResult.missing(
            f"not in local corpus ({len(self._cases)} cases)", provider=self.name
        )

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        if not self._statutes:
            return LookupResult.unavailable(
                "local corpus contains no statute records", provider=self.name
            )
        hit = self._statutes.get(statute_key(code, title, section))
        if hit:
            return LookupResult.hit(hit, provider=self.name)
        return LookupResult.missing(
            f"not in local corpus ({len(self._statutes)} statutes)", provider=self.name
        )

"""Law library backends.

A provider answers one question: "does this authority exist, and what does it
say?"  The return type is deliberately three-valued.

    FOUND        the library has this authority, here is its metadata
    NOT_FOUND    the library was reached and does not have it
    UNAVAILABLE  the library could not be reached, or does not cover this

Collapsing the last two would be the central design error of a tool like this.
``NOT_FOUND`` from a comprehensive library is strong evidence of a fabricated
citation.  ``UNAVAILABLE`` is no evidence at all, and must never be rendered to
a user as if the citation had been checked.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol, runtime_checkable

from .. import reporters


class LookupStatus(enum.Enum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


@dataclass
class Version:
    """One historical text of a provision, with the dates it was in force.

    ``effective_to`` of ``None`` means this is the text currently in force.
    Statutes and regulations are moving targets, and a document can quote a
    provision perfectly accurately while quoting a version that no longer
    exists; without version records that failure is undetectable.
    """

    text: str
    effective_from: str | None = None
    effective_to: str | None = None
    note: str = ""  # e.g. "as amended by Pub. L. 118-31"

    @property
    def current(self) -> bool:
        return self.effective_to is None

    @property
    def label(self) -> str:
        if self.current:
            return f"in force since {self.effective_from or 'an unrecorded date'}"
        return (
            f"in force {self.effective_from or '?'} to {self.effective_to}"
        )


@dataclass
class Authority:
    """What a law library knows about one authority."""

    cite: str
    case_name: str | None = None
    court: str | None = None
    court_id: str | None = None
    year: int | None = None
    date_filed: str | None = None
    first_page: int | None = None
    last_page: int | None = None
    text: str | None = None
    #: Negative treatment, e.g. ``["overruled by ...", "abrogated by ..."]``.
    treatment: list[str] = field(default_factory=list)
    #: Other citations to the same decision (parallel cites).
    parallel_cites: list[str] = field(default_factory=list)
    url: str | None = None
    source: str = ""
    #: The source skipped fetching the opinion this time (a rate or size
    #: budget), so missing pages or text say nothing about the opinion.
    deferred: bool = False
    #: Where first_page/last_page came from, when not the provider itself.
    pages_source: str | None = None
    #: Whether ``text`` is the full opinion or an excerpt.  Quote checking is
    #: only meaningful against full text.
    text_is_complete: bool = False
    #: Amendment history, oldest first.  Empty means the backend does not
    #: track versions, which is reported as unverified rather than current.
    versions: list[Version] = field(default_factory=list)
    #: ISO date the provision was repealed, if it was.
    repealed_on: str | None = None
    #: What replaced it, e.g. "superseded by 42 U.S.C. § 1985".
    superseded_by: str | None = None
    #: Set by a backend that genuinely tracks amendment history, so that an
    #: empty ``versions`` list means "no amendments" rather than "no data".
    tracks_versions: bool = False
    #: Set by a source that genuinely tracks subsequent treatment, so that an
    #: empty ``treatment`` list means "none recorded" rather than "not
    #: checked". No free case-law source sets this; the curated overlay in
    #: lawcitebuster.treatment sets it only for citations it actually lists.
    tracks_treatment: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    # -- version helpers ------------------------------------------------
    def current_version(self) -> Version | None:
        for v in self.versions:
            if v.current:
                return v
        return self.versions[-1] if self.versions else None

    def version_in_force(self, on: str) -> Version | None:
        """The version in force on an ISO date, or None if unknown."""
        for v in self.versions:
            start = v.effective_from or "0000-00-00"
            end = v.effective_to or "9999-12-31"
            if start <= on < end:
                return v
        return None

    def amendments_after(self, on: str) -> list[Version]:
        """Versions that took effect after ``on``.

        Each one is an amendment the document could not have accounted for.
        """
        return [
            v
            for v in self.versions
            if v.effective_from and v.effective_from > on
        ]

    def covers_page(self, page: int) -> bool | None:
        """Is ``page`` inside the opinion's page range?  None if unknown."""
        if self.first_page is None:
            return None
        if self.last_page is None:
            return None if page >= self.first_page else False
        return self.first_page <= page <= self.last_page


@dataclass
class LookupResult:
    status: LookupStatus
    authority: Authority | None = None
    detail: str = ""
    provider: str = ""

    @property
    def found(self) -> bool:
        return self.status is LookupStatus.FOUND

    @property
    def conclusive(self) -> bool:
        """True when the answer is evidence either way."""
        return self.status in (LookupStatus.FOUND, LookupStatus.NOT_FOUND)

    @classmethod
    def unavailable(cls, detail: str, provider: str = "") -> "LookupResult":
        return cls(LookupStatus.UNAVAILABLE, None, detail, provider)

    @classmethod
    def missing(cls, detail: str = "", provider: str = "") -> "LookupResult":
        return cls(LookupStatus.NOT_FOUND, None, detail, provider)

    @classmethod
    def hit(cls, authority: Authority, provider: str = "") -> "LookupResult":
        return cls(LookupStatus.FOUND, authority, "", provider)


@runtime_checkable
class Provider(Protocol):
    """Interface every law library backend implements."""

    name: str

    @property
    def comprehensive(self) -> bool:
        """Whether NOT_FOUND from this provider is meaningful.

        A firm's 200-opinion internal corpus is not comprehensive: a citation
        missing from it says nothing.  CourtListener's full US corpus is, for
        published US case law.
        """
        ...

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult: ...

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult: ...


# ---------------------------------------------------------------------------
# key normalization
# ---------------------------------------------------------------------------

_SQUASH = str.maketrans("", "", " .'’")


def normalize_reporter(reporter: str) -> str:
    rep = reporters.lookup(reporter)
    return rep.cite if rep else " ".join(reporter.split())


def case_key(volume: int | str, reporter: str, page: int | str) -> str:
    """Canonical lookup key, insensitive to spacing and punctuation."""
    rep = normalize_reporter(reporter).translate(_SQUASH).lower()
    return f"{int(volume)}|{rep}|{int(page)}"


def statute_key(code: str, title: str | None, section: str) -> str:
    code_n = code.translate(_SQUASH).lower()
    title_n = str(title).strip() if title else ""
    section_n = re.sub(r"\s+", "", str(section)).lower().rstrip(".")
    return f"{code_n}|{title_n}|{section_n}"


# ---------------------------------------------------------------------------
# Library: a prioritized stack of providers
# ---------------------------------------------------------------------------


class Library:
    """A stack of providers queried in order until one gives a real answer.

    ``NOT_FOUND`` only propagates as ``NOT_FOUND`` if at least one provider in
    the stack is comprehensive for the kind of authority being looked up.
    Otherwise the result is downgraded to ``UNAVAILABLE``, so a thin local
    corpus can never cause a real case to be called fake.
    """

    def __init__(
        self,
        providers: Iterable[Provider],
        cache: Any = None,
        known_treatment: bool = True,
    ) -> None:
        self.providers: list[Provider] = list(providers)
        self.cache = cache
        self.calls = 0
        self.errors: list[str] = []
        #: Overlay the shipped list of known overrulings onto results whose
        #: provider has no treatment data. Partial by construction: it can
        #: only ever turn an unverified into a failure, never into a pass.
        self.known_treatment = known_treatment
        self.treatment_hits = 0

    def __bool__(self) -> bool:
        return bool(self.providers)

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    @property
    def comprehensive(self) -> bool:
        return any(getattr(p, "comprehensive", False) for p in self.providers)

    def _resolve(self, method: str, key: str, *args: Any) -> LookupResult:
        if self.cache is not None:
            cached = self.cache.get(f"{method}:{key}")
            if cached is not None:
                return cached

        negative: LookupResult | None = None
        unavailable: list[str] = []
        out_of_scope: list[str] = []

        for provider in self.providers:
            self.calls += 1
            try:
                result = getattr(provider, method)(*args)
            except Exception as exc:  # noqa: BLE001 - never let a backend kill a run
                msg = f"{provider.name}: {type(exc).__name__}: {exc}"
                self.errors.append(msg)
                unavailable.append(msg)
                continue

            result.provider = result.provider or provider.name
            if result.found:
                self._overlay_treatment(result)
                if self.cache is not None:
                    self.cache.set(f"{method}:{key}", result)
                return result
            if result.status is LookupStatus.NOT_FOUND:
                if getattr(provider, "comprehensive", False):
                    if self.cache is not None:
                        self.cache.set(f"{method}:{key}", result)
                    return result
                negative = negative or result
            else:
                detail = result.detail or ""
                if detail.startswith("covers "):
                    # "covers case law only": this provider is simply the
                    # wrong library for this kind of citation. Said only if
                    # no provider had anything more useful to say.
                    out_of_scope.append(f"{provider.name}: {detail}")
                elif not provider.name or detail.startswith(provider.name):
                    unavailable.append(detail)
                else:
                    unavailable.append(f"{provider.name}: {detail}")

        # No provider found it and none that denied it was comprehensive.
        if negative is not None and not self.comprehensive:
            return LookupResult.unavailable(
                "not present in the configured libraries, but none of them is "
                "comprehensive, so this is not evidence the authority does not exist",
                provider=negative.provider,
            )
        if unavailable:
            return LookupResult.unavailable("; ".join(unavailable))
        if out_of_scope:
            return LookupResult.unavailable("; ".join(out_of_scope))
        return LookupResult.unavailable("no provider could answer")

    def _overlay_treatment(self, result: LookupResult) -> None:
        """Attach known negative treatment when the provider had none."""
        if not self.known_treatment or result.authority is None:
            return
        try:
            from ..treatment import apply_to
        except Exception:  # pragma: no cover - overlay is a bonus
            return
        try:
            if apply_to(result.authority):
                self.treatment_hits += 1
        except Exception:  # pragma: no cover
            pass

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        return self._resolve(
            "lookup_case", case_key(volume, reporter, page), volume, reporter, page
        )

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        return self._resolve(
            "lookup_statute", statute_key(code, title, section), code, title, section
        )


def build_library(
    corpus: str | None = None,
    courtlistener: bool = False,
    courtlistener_token: str | None = None,
    ecfr: bool = False,
    cache_path: str | None = None,
    timeout: float = 15.0,
    ecfr_compare_as_of: str | None = None,
) -> Library | None:
    """Assemble a :class:`Library` from the requested backends."""
    from .cache import FileCache
    from .corpus import CorpusProvider

    providers: list[Provider] = []
    if corpus:
        providers.append(CorpusProvider(corpus))
    if courtlistener:
        from .courtlistener import CourtListenerProvider

        providers.append(CourtListenerProvider(token=courtlistener_token, timeout=timeout))
    if ecfr:
        from .ecfr import EcfrProvider

        providers.append(
            EcfrProvider(timeout=timeout, compare_as_of=ecfr_compare_as_of)
        )

    if not providers:
        return None
    cache = FileCache(cache_path) if cache_path else None
    return Library(providers, cache=cache)

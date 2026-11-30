"""CourtListener backend (Free Law Project).

Covers published US federal and state case law, which makes it the one backend
whose ``NOT_FOUND`` is strong evidence that a citation was invented.

Two caveats are deliberately surfaced rather than hidden:

1. CourtListener exposes no simple "has this been overruled" field, so this
   provider never populates :attr:`Authority.treatment`.  The negative
   treatment check therefore reports *unverified* rather than *clean* when
   this is the only backend.  A tool that quietly reported "no negative
   treatment found" from a source that does not track negative treatment
   would be worse than no tool at all.
2. An unauthenticated caller is rate limited.  Pass a token
   (``--cl-token`` or ``COURTLISTENER_TOKEN``) for real workloads.

The HTTP calls here were written against the documented v4 API but could not
be exercised against the live service in the environment where this package
was built, so treat the wire details as the part most likely to need a fix.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import Authority, LookupResult, normalize_reporter

API_ROOT = "https://www.courtlistener.com/api/rest/v4"
USER_AGENT = "lawcitebuster/0.1 (+citation verification)"


class CourtListenerProvider:
    """Verifies case citations against CourtListener."""

    name = "courtlistener"

    def __init__(
        self,
        token: str | None = None,
        timeout: float = 15.0,
        fetch_text: bool = True,
        min_interval: float = 0.35,
        api_root: str = API_ROOT,
        opener: Any = None,
    ) -> None:
        self.token = token or os.environ.get("COURTLISTENER_TOKEN") or None
        self.timeout = timeout
        self.fetch_text = fetch_text
        self.min_interval = min_interval
        self.api_root = api_root.rstrip("/")
        self._opener = opener or urllib.request.build_opener()
        self._last_call = 0.0

    # -- plumbing -------------------------------------------------------
    @property
    def comprehensive(self) -> bool:
        return True

    def _throttle(self) -> None:
        gap = time.monotonic() - self._last_call
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last_call = time.monotonic()

    def _request(self, path: str, data: dict[str, str] | None = None) -> Any:
        self._throttle()
        url = f"{self.api_root}/{path.lstrip('/')}"
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
        req = urllib.request.Request(url, data=body)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "application/json")
        if self.token:
            req.add_header("Authorization", f"Token {self.token}")
        with self._opener.open(req, timeout=self.timeout) as resp:
            payload = resp.read().decode("utf-8", errors="replace")
        return json.loads(payload) if payload else None

    # -- lookups --------------------------------------------------------
    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        cite = f"{volume} {normalize_reporter(reporter)} {page}"
        try:
            payload = self._request("citation-lookup/", {"text": cite})
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                return LookupResult.unavailable(
                    "rate limited by CourtListener; supply an API token",
                    provider=self.name,
                )
            if exc.code in (401, 403):
                return LookupResult.unavailable(
                    f"CourtListener rejected the credentials (HTTP {exc.code})",
                    provider=self.name,
                )
            return LookupResult.unavailable(
                f"CourtListener HTTP {exc.code}", provider=self.name
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return LookupResult.unavailable(
                f"could not reach CourtListener: {exc}", provider=self.name
            )

        entries = payload if isinstance(payload, list) else [payload] if payload else []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            clusters = entry.get("clusters") or []
            status = entry.get("status")
            if clusters:
                return LookupResult.hit(
                    self._authority(cite, clusters[0], extra_clusters=len(clusters) - 1),
                    provider=self.name,
                )
            if status in (404, "404"):
                return LookupResult.missing(
                    entry.get("error_message")
                    or "CourtListener has no case at this citation",
                    provider=self.name,
                )
            if status in (400, "400", 429, "429"):
                return LookupResult.unavailable(
                    entry.get("error_message") or f"CourtListener status {status}",
                    provider=self.name,
                )
        return LookupResult.missing(
            "CourtListener returned no matching cluster", provider=self.name
        )

    def _authority(
        self, cite: str, cluster: dict[str, Any], extra_clusters: int = 0
    ) -> Authority:
        date_filed = cluster.get("date_filed")
        year = None
        if date_filed:
            try:
                year = int(str(date_filed)[:4])
            except ValueError:
                year = None

        court = cluster.get("court") or {}
        if isinstance(court, str):
            court_name, court_id = court, None
        else:
            court_name = court.get("full_name") or court.get("short_name")
            court_id = court.get("id")

        parallel = []
        for c in cluster.get("citations") or []:
            if isinstance(c, dict):
                parts = [str(c.get("volume", "")), str(c.get("reporter", "")), str(c.get("page", ""))]
                joined = " ".join(p for p in parts if p and p != "None")
                if joined:
                    parallel.append(joined)
            elif isinstance(c, str):
                parallel.append(c)

        url = cluster.get("absolute_url")
        if url and url.startswith("/"):
            url = "https://www.courtlistener.com" + url

        authority = Authority(
            cite=cite,
            case_name=cluster.get("case_name")
            or cluster.get("case_name_full")
            or cluster.get("case_name_short"),
            court=court_name,
            court_id=court_id,
            year=year,
            date_filed=date_filed,
            parallel_cites=parallel,
            url=url,
            source=self.name,
            # Intentionally empty: see the module docstring.
            treatment=[],
            raw={"extra_clusters": extra_clusters, "cluster_id": cluster.get("id")},
        )
        if self.fetch_text:
            text, complete = self._opinion_text(cluster)
            authority.text = text
            authority.text_is_complete = complete
        return authority

    def _opinion_text(self, cluster: dict[str, Any]) -> tuple[str | None, bool]:
        """Best-effort full opinion text, used for quote verification."""
        cluster_id = cluster.get("id")
        if not cluster_id:
            return None, False
        try:
            payload = self._request(f"opinions/?cluster={cluster_id}")
        except Exception:  # noqa: BLE001 - text is a bonus, not a requirement
            return None, False
        results = (payload or {}).get("results") or []
        chunks: list[str] = []
        for opinion in results:
            for field in ("plain_text", "xml_harvard", "html_with_citations", "html"):
                value = opinion.get(field)
                if value:
                    chunks.append(_strip_tags(value) if field != "plain_text" else value)
                    break
        if not chunks:
            return None, False
        return "\n\n".join(chunks), True

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        return LookupResult.unavailable(
            "CourtListener does not serve statutory text", provider=self.name
        )


def _strip_tags(markup: str) -> str:
    import re

    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", markup, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    for entity, char in (
        ("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
        ("&quot;", '"'), ("&#8217;", "’"), ("&#8220;", "“"),
        ("&#8221;", "”"),
    ):
        text = text.replace(entity, char)
    return re.sub(r"[ \t]+", " ", text)

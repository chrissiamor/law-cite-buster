"""eCFR backend for Code of Federal Regulations sections.

The eCFR offers a dated full-text endpoint, which is what makes an otherwise
invisible class of error catchable: a regulation quoted as it read years ago,
after it has since been amended.  Pass ``as_of`` to check a document against
the CFR as it stood on a given date.

As with the CourtListener backend, the wire calls were written against the
documented API but not exercised live in the build environment.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from . import Authority, LookupResult, Version

API_ROOT = "https://www.ecfr.gov/api/versioner/v1"
USER_AGENT = "lawcitebuster/0.1 (+regulation verification)"


class EcfrProvider:
    """Verifies ``N C.F.R. § X`` citations against the eCFR."""

    name = "ecfr"

    def __init__(
        self,
        timeout: float = 15.0,
        as_of: str | None = None,
        api_root: str = API_ROOT,
        opener: Any = None,
        compare_as_of: str | None = None,
    ) -> None:
        self.timeout = timeout
        self.as_of = as_of or _dt.date.today().isoformat()
        self.api_root = api_root.rstrip("/")
        self._opener = opener or urllib.request.build_opener()
        #: A second date to fetch, so the text in force then can be compared
        #: with the text in force now. Set from the document's own date, which
        #: is what makes "this regulation has changed since" detectable.
        self.compare_as_of = compare_as_of

    @property
    def comprehensive(self) -> bool:
        # Comprehensive for the CFR, and only the CFR.  lookup_statute returns
        # UNAVAILABLE for every other code, so a miss elsewhere is never
        # mistaken for a denial.
        return True

    def _get(self, path: str, params: dict[str, str] | None = None) -> str:
        url = f"{self.api_root}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url)
        req.add_header("User-Agent", USER_AGENT)
        with self._opener.open(req, timeout=self.timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def lookup_case(self, volume: int, reporter: str, page: int) -> LookupResult:
        return LookupResult.unavailable(
            "eCFR serves regulations, not case law", provider=self.name
        )

    def lookup_statute(self, code: str, title: str | None, section: str) -> LookupResult:
        squashed = code.replace(".", "").replace(" ", "").upper()
        if squashed != "CFR":
            return LookupResult.unavailable(
                f"eCFR does not cover {code}", provider=self.name
            )
        if not title:
            return LookupResult.unavailable(
                "a CFR citation needs a title number to be checkable",
                provider=self.name,
            )

        # eCFR expects the bare section number, e.g. "1.501" for § 1.501-1.
        section_id = re.sub(r"\s+", "", section)
        try:
            raw = self._get(
                f"full/{self.as_of}/title-{int(title)}.xml",
                {"section": section_id},
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return LookupResult.missing(
                    f"eCFR has no {title} C.F.R. § {section} as of {self.as_of}",
                    provider=self.name,
                )
            return LookupResult.unavailable(f"eCFR HTTP {exc.code}", provider=self.name)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            return LookupResult.unavailable(
                f"could not reach eCFR: {exc}", provider=self.name
            )

        text = _xml_to_text(raw)
        if not text.strip():
            return LookupResult.missing(
                f"eCFR returned no text for {title} C.F.R. § {section}",
                provider=self.name,
            )

        versions = self._version_history(int(title), section_id, text)

        return LookupResult.hit(
            Authority(
                cite=f"{title} C.F.R. § {section}",
                text=text,
                text_is_complete=True,
                date_filed=self.as_of,
                url=(
                    "https://www.ecfr.gov/current/title-"
                    f"{title}/section-{section_id}"
                ),
                source=self.name,
                versions=versions,
                # The eCFR serves dated snapshots, so comparing two dates is a
                # real amendment check. Only claim that when a comparison date
                # was actually supplied and fetched.
                tracks_versions=bool(versions),
                raw={"as_of": self.as_of, "compare_as_of": self.compare_as_of},
            ),
            provider=self.name,
        )

    def _version_history(
        self, title: int, section_id: str, current_text: str
    ) -> list[Version]:
        """Fetch the text in force on ``compare_as_of`` and compare it.

        Returns an empty list when no comparison date was given or the older
        snapshot could not be fetched: an unverified comparison must not look
        like a finding of "no amendments".
        """
        if not self.compare_as_of or self.compare_as_of >= self.as_of:
            return []
        try:
            raw = self._get(
                f"full/{self.compare_as_of}/title-{title}.xml",
                {"section": section_id},
            )
        except Exception:  # noqa: BLE001 - absence of history is not an error
            return []

        then = _xml_to_text(raw)
        if not then.strip():
            return []
        if _squash(then) == _squash(current_text):
            # Unchanged between the two dates. One version, still in force.
            return [
                Version(
                    text=current_text,
                    effective_from=self.compare_as_of,
                    effective_to=None,
                    note=f"unchanged between {self.compare_as_of} and {self.as_of}",
                )
            ]
        return [
            Version(
                text=then,
                effective_from=None,
                effective_to=self.as_of,
                note=f"text in force on {self.compare_as_of}",
            ),
            Version(
                text=current_text,
                effective_from=self.as_of,
                effective_to=None,
                note=f"text in force on {self.as_of}",
            ),
        ]


def _squash(text: str) -> str:
    """Whitespace-insensitive form, so reflowed XML is not read as an amendment."""
    return " ".join(text.split())


def _xml_to_text(raw: str) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"[ \t]+", " ", " ".join(root.itertext()))

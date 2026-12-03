"""Normalization and fuzzy matching, with no third-party dependencies.

``rapidfuzz`` is used when present because it is much faster on long opinions,
but every function here works without it.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

try:  # pragma: no cover - optional speedup
    from rapidfuzz import fuzz as _rf_fuzz  # type: ignore
except Exception:  # pragma: no cover
    _rf_fuzz = None


_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")
_ELLIPSIS_RE = re.compile(r"\s*(?:\.\s*\.\s*\.|…|\*\s*\*\s*\*)\s*")
#: A word broken across a line in a PDF: "in- terests", "Taglie-\nri".
#: Only a true hyphen (ASCII, Unicode hyphen, soft hyphen) followed by
#: whitespace joins; an en or em dash at a line end is punctuation and is
#: left alone, and "case-specific" (no space) is untouched.
_LINE_BREAK_HYPHEN_RE = re.compile(r"(?<=[^\W\d_])[-\u2010\u00ad]\s+(?=[^\W\d_])")
#: A bracketed alteration and the word it is attached to: "lay[ing]",
#: "[t]he", "[the child]". The source has different letters there, so the
#: quotation is checked as the pieces on either side.
_ALTERED_WORD_RE = re.compile(r"[^\s\[\]]*\[[^\]]{0,60}\][^\s\[\]]*")
_BRACKETS_RE = re.compile(r"\[[^\]]{0,40}\]")
_FOOTNOTE_MARK_RE = re.compile(r"(?<=\w)\s*\[?(?:fn)?\d{1,3}\]?(?=\s|$)")

#: Corporate and procedural noise stripped before comparing case names.
_NAME_NOISE = (
    "incorporated", "inc", "llc", "llp", "lp", "ltd", "limited", "corp",
    "corporation", "co", "company", "plc", "na", "nv", "sa", "gmbh", "ag",
    "et", "al", "etal", "the", "of", "and", "a", "an",
)

_PARTY_ALIASES = {
    "us": "unitedstates",
    "usa": "unitedstates",
    "unitedstatesofamerica": "unitedstates",
    "commissioner": "cir",
    "commissionerofinternalrevenue": "cir",
    "secretary": "sec",
    "peopleofthestate": "people",
    "stateof": "state",
}


def fold(text: str) -> str:
    """Unicode-normalize and unify quotes and dashes."""
    text = unicodedata.normalize("NFKC", text)
    for src, dst in (
        ("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"),
        ("‐", "-"), ("‑", "-"), ("‒", "-"), ("–", "-"),
        ("—", "-"), (" ", " "),
    ):
        text = text.replace(src, dst)
    return text


def normalize(text: str, keep_punct: bool = False) -> str:
    """Lowercase, strip punctuation and collapse whitespace."""
    text = fold(text).lower()
    if not keep_punct:
        text = _PUNCT_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def normalize_for_quote_search(text: str) -> str:
    """Normalization applied to both haystack and needle before comparison.

    Removes bracketed alterations (``[sic]``, ``[t]he``) and stray footnote
    markers, which are the two things that most often make a correctly quoted
    passage fail a naive substring test.
    """
    text = dehyphenate(text)
    text = fold(text)
    text = _BRACKETS_RE.sub(" ", text)
    text = _FOOTNOTE_MARK_RE.sub(" ", text)
    return normalize(text)


def dehyphenate(text: str) -> str:
    """Rejoin words a PDF broke across lines ("in- terests" -> "interests")."""
    return _LINE_BREAK_HYPHEN_RE.sub("", text)


def quote_fragments(quote: str, min_words: int = 4) -> list[str]:
    """Split a quotation into independently searchable fragments.

    Split at omissions (". . .", "…", "* * *") and at bracketed alterations
    ("lay[ing]", "[t]he"), since neither is expected to appear verbatim in
    the source; each side is checked separately.
    """
    quote = dehyphenate(quote)
    pieces = []
    for part in _ELLIPSIS_RE.split(quote):
        pieces.extend(_ALTERED_WORD_RE.split(part))
    parts = [normalize_for_quote_search(p) for p in pieces]
    kept = [p for p in parts if len(p.split()) >= min_words]
    if kept:
        return kept
    whole = normalize_for_quote_search(quote)
    return [whole] if whole else []


def ratio(a: str, b: str) -> float:
    """Similarity in ``[0, 1]`` between two short strings."""
    if not a or not b:
        return 0.0
    if _rf_fuzz is not None:  # pragma: no cover
        return float(_rf_fuzz.ratio(a, b)) / 100.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def token_set_ratio(a: str, b: str) -> float:
    """Order-insensitive similarity, for party names that get reordered."""
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    if _rf_fuzz is not None:  # pragma: no cover
        return float(_rf_fuzz.token_set_ratio(a, b)) / 100.0
    inter = ta & tb
    return (2 * len(inter)) / (len(ta) + len(tb))


def best_window_ratio(needle: str, haystack: str, step: int = 0) -> float:
    """Highest similarity between ``needle`` and any same-length window.

    Used to tell "this quote is slightly misquoted" apart from "this quote is
    not in this opinion at all", which deserve very different messages.
    """
    if not needle or not haystack:
        return 0.0
    n, h = len(needle), len(haystack)
    if n >= h:
        return ratio(needle, haystack)
    if step <= 0:
        step = max(1, n // 4)
    best = 0.0
    anchor = needle[: max(8, n // 8)]
    # Prefer windows that share an anchor prefix; fall back to a coarse sweep.
    positions = []
    start = haystack.find(anchor)
    while start != -1 and len(positions) < 64:
        positions.append(start)
        start = haystack.find(anchor, start + 1)
    if not positions:
        positions = list(range(0, h - n + 1, step))
    for pos in positions:
        window = haystack[max(0, pos - step) : pos + n + step]
        best = max(best, ratio(needle, window))
        if best > 0.98:
            break
    return best


def normalize_case_name(name: str) -> str:
    """Reduce a case name to comparable party tokens.

    ``Roe v. Wade`` and ``Jane Roe, et al. v. Henry Wade`` normalize close
    enough to match; ``Roe v. Wade`` and ``Doe v. Bolton`` do not.
    """
    # Collapse initialisms before punctuation is stripped, so "U.S." becomes
    # one token "us" rather than two ("u", "s") and can alias to
    # "unitedstates". Done first because normalize() removes the dots.
    text = re.sub(
        r"\b(?:[A-Za-z]\.){2,}",
        lambda m: m.group(0).replace(".", ""),
        fold(name),
    )
    text = normalize(text)
    text = re.sub(r"\bv(?:s?\.?)\b", " v ", text)
    text = re.sub(r"\b(?:in re|ex parte|in the matter of)\b", " inre ", text)
    tokens = [t for t in text.split() if t and t not in _NAME_NOISE]
    tokens = [_PARTY_ALIASES.get(t, t) for t in tokens]
    return " ".join(tokens)


def case_names_match(a: str | None, b: str | None, threshold: float = 0.82) -> tuple[bool, float]:
    """Compare two case names, returning ``(matched, score)``."""
    if not a or not b:
        return True, 1.0  # nothing to contradict
    na, nb = normalize_case_name(a), normalize_case_name(b)
    if not na or not nb:
        return True, 1.0
    if na == nb:
        return True, 1.0

    score = max(ratio(na, nb), token_set_ratio(na, nb))

    # A shared distinctive surname on both sides of "v" is strong evidence,
    # since short-form names drop first names and institutional suffixes.
    def parties(text: str) -> tuple[set[str], set[str]]:
        if " v " in text:
            left, right = text.split(" v ", 1)
        else:
            left, right = text, ""
        return set(left.split()), set(right.split())

    la, ra = parties(na)
    lb, rb = parties(nb)
    if (la & lb) and (ra & rb):
        score = max(score, 0.9)
    elif na in nb or nb in na:
        score = max(score, 0.88)

    return score >= threshold, round(score, 3)


def contains_normalized(needle: str, haystack: str) -> bool:
    return bool(needle) and needle in haystack


def snippet(text: str, around: str, width: int = 120) -> str:
    """A short excerpt of ``text`` near ``around``, for evidence in reports."""
    idx = text.find(around[:40]) if around else -1
    if idx < 0:
        return " ".join(text.split())[:width]
    lo = max(0, idx - width // 3)
    return " ".join(text[lo : lo + width].split())

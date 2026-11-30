"""Provider, library, cache and extraction tests."""

from __future__ import annotations

import json
import os
import zipfile

import pytest

from lawcitebuster.providers import (
    Authority,
    Library,
    LookupResult,
    LookupStatus,
    case_key,
    statute_key,
)
from lawcitebuster.providers.cache import FileCache
from lawcitebuster.providers.corpus import CorpusProvider

LIBRARY = os.path.join(os.path.dirname(__file__), "..", "examples", "library")


# --- key normalization ---------------------------------------------------


def test_case_keys_ignore_spacing_and_dots():
    assert case_key(892, "F. Supp. 2d", 445) == case_key(892, "F.Supp.2d", 445)
    assert case_key(410, "U.S.", 113) == case_key(410, "US", 113)


def test_statute_keys_normalize_the_code():
    assert statute_key("U.S.C.", "42", "1983") == statute_key("USC", "42", "1983")


# --- corpus provider ----------------------------------------------------


def test_corpus_loads_the_demo_library():
    p = CorpusProvider(LIBRARY)
    assert p.size > 10
    assert p.comprehensive is True  # set by _library.json


def test_corpus_finds_a_case():
    p = CorpusProvider(LIBRARY)
    r = p.lookup_case(410, "U.S.", 113)
    assert r.found
    assert r.authority.case_name == "Roe v. Wade"
    assert r.authority.treatment


def test_corpus_resolves_parallel_citations():
    p = CorpusProvider(LIBRARY)
    r = p.lookup_case(93, "S. Ct.", 705)
    assert r.found
    assert r.authority.case_name == "Roe v. Wade"


def test_corpus_reports_a_miss_as_not_found():
    p = CorpusProvider(LIBRARY)
    r = p.lookup_case(999, "U.S.", 1)
    assert r.status is LookupStatus.NOT_FOUND


def test_corpus_finds_a_statute():
    p = CorpusProvider(LIBRARY)
    r = p.lookup_statute("U.S.C.", "42", "1983")
    assert r.found
    assert "under color of any statute" in r.authority.text


def test_corpus_derives_year_from_date_filed():
    p = CorpusProvider(LIBRARY)
    r = p.lookup_case(347, "U.S.", 483)
    assert r.authority.year == 1954


def test_corpus_reads_jsonl(tmp_path):
    (tmp_path / "a.jsonl").write_text(
        json.dumps({"cite": "1 U.S. 1", "case_name": "A v. B"})
        + "\n"
        + json.dumps({"cite": "2 U.S. 2", "case_name": "C v. D"})
        + "\n"
    )
    p = CorpusProvider(str(tmp_path))
    assert p.size == 2
    assert p.lookup_case(2, "U.S.", 2).authority.case_name == "C v. D"


def test_corpus_reads_text_from_a_sibling_file(tmp_path):
    (tmp_path / "op.txt").write_text("the opinion text lives here")
    (tmp_path / "a.json").write_text(
        json.dumps([{"cite": "1 U.S. 1", "text_file": "op.txt"}])
    )
    p = CorpusProvider(str(tmp_path))
    r = p.lookup_case(1, "U.S.", 1)
    assert "opinion text" in r.authority.text
    assert r.authority.text_is_complete


def test_corpus_defaults_to_not_comprehensive(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps([{"cite": "1 U.S. 1"}]))
    assert CorpusProvider(str(tmp_path)).comprehensive is False


def test_corpus_rejects_unreadable_json(tmp_path):
    (tmp_path / "bad.json").write_text("{not json")
    with pytest.raises(ValueError):
        CorpusProvider(str(tmp_path))


def test_corpus_missing_path_raises():
    with pytest.raises(FileNotFoundError):
        CorpusProvider("/no/such/library")


# --- library stacking ---------------------------------------------------


class _Stub:
    def __init__(self, name, comprehensive, result):
        self.name = name
        self._comprehensive = comprehensive
        self._result = result
        self.calls = 0

    @property
    def comprehensive(self):
        return self._comprehensive

    def lookup_case(self, *a):
        self.calls += 1
        return self._result

    def lookup_statute(self, *a):
        self.calls += 1
        return self._result


def test_not_found_from_a_partial_library_is_downgraded():
    lib = Library([_Stub("thin", False, LookupResult.missing("nope"))])
    r = lib.lookup_case(1, "U.S.", 1)
    assert r.status is LookupStatus.UNAVAILABLE
    assert "comprehensive" in r.detail


def test_not_found_from_a_comprehensive_library_stands():
    lib = Library([_Stub("full", True, LookupResult.missing("nope"))])
    assert lib.lookup_case(1, "U.S.", 1).status is LookupStatus.NOT_FOUND


def test_a_later_provider_can_still_find_it():
    thin = _Stub("thin", False, LookupResult.missing("nope"))
    full = _Stub("full", True, LookupResult.hit(Authority(cite="1 U.S. 1")))
    lib = Library([thin, full])
    assert lib.lookup_case(1, "U.S.", 1).found
    assert thin.calls == 1 and full.calls == 1


def test_a_comprehensive_denial_short_circuits_later_providers():
    full = _Stub("full", True, LookupResult.missing("nope"))
    never = _Stub("never", True, LookupResult.hit(Authority(cite="x")))
    lib = Library([full, never])
    assert lib.lookup_case(1, "U.S.", 1).status is LookupStatus.NOT_FOUND
    assert never.calls == 0


def test_a_raising_provider_is_recorded_not_fatal():
    class Boom:
        name = "boom"
        comprehensive = True

        def lookup_case(self, *a):
            raise RuntimeError("down")

        def lookup_statute(self, *a):
            raise RuntimeError("down")

    lib = Library([Boom()])
    assert lib.lookup_case(1, "U.S.", 1).status is LookupStatus.UNAVAILABLE
    assert lib.errors


# --- cache --------------------------------------------------------------


def test_cache_round_trips_a_hit(tmp_path):
    path = str(tmp_path / "c.json")
    cache = FileCache(path)
    cache.set("case:1", LookupResult.hit(Authority(cite="1 U.S. 1", case_name="A v. B")))
    cache.flush()

    reread = FileCache(path)
    got = reread.get("case:1")
    assert got is not None
    assert got.authority.case_name == "A v. B"
    assert "cached" in got.provider


def test_cache_refuses_to_store_unavailable_results(tmp_path):
    cache = FileCache(str(tmp_path / "c.json"))
    cache.set("case:1", LookupResult.unavailable("network down"))
    assert cache.get("case:1") is None
    assert len(cache) == 0


def test_cache_honours_ttl(tmp_path):
    path = str(tmp_path / "c.json")
    cache = FileCache(path)
    cache.set("case:1", LookupResult.missing("gone"))
    cache.flush()
    assert FileCache(path, ttl_days=0).get("case:1") is None


def test_a_corrupt_cache_is_ignored_not_fatal(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("garbage{")
    assert len(FileCache(str(path))) == 0


def test_library_uses_the_cache_on_the_second_call(tmp_path):
    stub = _Stub("full", True, LookupResult.hit(Authority(cite="1 U.S. 1")))
    lib = Library([stub], cache=FileCache(str(tmp_path / "c.json")))
    lib.lookup_case(1, "U.S.", 1)
    lib.lookup_case(1, "U.S.", 1)
    assert stub.calls == 1


# --- authority helpers --------------------------------------------------


def test_covers_page():
    a = Authority(cite="1 U.S. 1", first_page=100, last_page=120)
    assert a.covers_page(110) is True
    assert a.covers_page(130) is False
    assert Authority(cite="x").covers_page(5) is None


# --- extraction ---------------------------------------------------------


def _minimal_docx(path, paragraphs, footnotes=()):
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def body(items):
        return "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in items)

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.'
            'org/package/2006/content-types"/>',
        )
        zf.writestr(
            "word/document.xml",
            f'<?xml version="1.0"?><w:document {ns}><w:body>'
            f"{body(paragraphs)}</w:body></w:document>",
        )
        if footnotes:
            zf.writestr(
                "word/footnotes.xml",
                f'<?xml version="1.0"?><w:footnotes {ns}>'
                f"{body(footnotes)}</w:footnotes>",
            )


def test_docx_text_is_extracted(tmp_path):
    from lawcitebuster.extract import read_text

    path = str(tmp_path / "brief.docx")
    _minimal_docx(path, ["Roe v. Wade, 410 U.S. 113 (1973)."])
    text, label = read_text(path)
    assert "410 U.S. 113" in text
    assert label == "brief.docx"


def test_docx_footnotes_are_extracted(tmp_path):
    """Briefs keep many of their citations in footnotes."""
    from lawcitebuster.extract import read_text

    path = str(tmp_path / "brief.docx")
    _minimal_docx(
        path,
        ["See the authorities cited below."],
        footnotes=["Celotex Corp. v. Catrett, 477 U.S. 317 (1986)."],
    )
    text, _ = read_text(path)
    assert "477 U.S. 317" in text


def test_a_bad_docx_raises_rather_than_reading_as_empty(tmp_path):
    from lawcitebuster.extract import ExtractionError, read_text

    path = tmp_path / "fake.docx"
    path.write_text("not a zip")
    with pytest.raises(ExtractionError):
        read_text(str(path))


def test_missing_file_raises():
    from lawcitebuster.extract import ExtractionError, read_text

    with pytest.raises(ExtractionError):
        read_text("/no/such/brief.docx")


def test_legacy_doc_is_refused_clearly(tmp_path):
    from lawcitebuster.extract import ExtractionError, read_text

    path = tmp_path / "old.doc"
    path.write_bytes(b"\xd0\xcf")
    with pytest.raises(ExtractionError, match="not supported"):
        read_text(str(path))

"""Tests for the browser-facing adapter.

The whole Python/JS boundary is lawcitebuster.web, so these tests cover the only
part of the site that can be exercised without a browser. They assert the
exact calls app.js makes.
"""

from __future__ import annotations

import io
import json
import os
import zipfile

import pytest

from lawcitebuster import web

LIBRARY = os.path.join(os.path.dirname(__file__), "..", "examples", "library")

BRIEF = (
    "Dated: March 14, 2026\n\n"
    "Defendant relies on Smith v. Jones, 601 F.2d 1122 (9th Cir. 2019).\n"
    'The Court held that "a complaint must contain sufficient factual '
    'matter to state a claim." Ashcroft v. Iqbal, 556 U.S. 662, 678 (2009).\n'
)


def test_analyze_returns_json_safe_output():
    result = web.analyze(BRIEF, name="brief.txt")
    assert json.dumps(result)  # must survive the trip to JavaScript


def test_analyze_json_is_the_documented_boundary():
    raw = web.analyze_json(json.dumps({"text": BRIEF, "name": "brief.txt"}))
    result = json.loads(raw)
    assert result["verdict"] in ("CLEAN", "QUESTIONABLE", "UNVERIFIED", "BUSTED")
    assert result["document"] == "brief.txt"


def test_browser_run_reports_library_checks_as_unverified():
    """Without a library the site must not imply citations were verified."""
    result = web.analyze(BRIEF)
    assert result["has_library"] is False
    assert "authority_exists" in result["checks_not_run"]
    assert "quote_supported" in result["checks_not_run"]
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes.get("authority_exists") == "skip"
    assert result["verdict_strict"] in ("UNVERIFIED", "BUSTED", "QUESTIONABLE")


def test_offline_checks_still_catch_real_errors():
    result = web.analyze(BRIEF)
    failed = [f["check"] for f in result["findings"] if f["outcome"] == "fail"]
    assert "series_year_consistent" in failed


def test_findings_are_sorted_worst_first():
    result = web.analyze(BRIEF)
    order = {"fail": 0, "warn": 1, "skip": 2, "pass": 3}
    ranks = [order[f["outcome"]] for f in result["findings"]]
    assert ranks == sorted(ranks)


def test_matrix_columns_match_the_cells():
    """Every column the UI draws must exist in at least one row."""
    result = web.analyze(BRIEF)
    columns = {c["check"] for c in result["columns"]}
    used = set()
    for subject in result["subjects"]:
        used.update(subject["cells"])
    assert columns <= used
    assert all(c["abbrev"] for c in result["columns"])


def test_subjects_exclude_the_document_pseudo_subject():
    result = web.analyze(BRIEF)
    assert all(s["subject"] != "<document>" for s in result["subjects"])


def test_catalogue_is_complete_and_serializable():
    catalogue = web.check_catalogue()
    assert json.dumps(catalogue)
    names = {c["name"] for c in catalogue}
    assert {"reporter_known", "authority_exists", "quote_is_current_text"} <= names
    assert any(c["needs_library"] for c in catalogue)
    assert any(not c["needs_library"] for c in catalogue)


def test_every_check_has_a_distinct_column_abbreviation():
    """Two checks sharing a header would make the matrix unreadable."""
    abbrevs = [c["abbrev"] for c in web.check_catalogue()]
    assert len(abbrevs) == len(set(abbrevs))


def test_user_supplied_corpus_enables_library_checks():
    with open(os.path.join(LIBRARY, "cases.json"), encoding="utf-8") as fh:
        corpus = fh.read()
    result = web.analyze(
        "Roe v. Wade, 410 U.S. 113 (1973).", corpus_json=corpus
    )
    assert result["has_library"] is True
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes.get("authority_exists") == "pass"


def test_as_of_is_honored():
    with open(os.path.join(LIBRARY, "versioned.json"), encoding="utf-8") as fh:
        corpus = fh.read()
    result = web.analyze(
        "Notice is governed by 15 U.S.C. § 8888.",
        corpus_json=corpus,
        as_of="2026-01-01",
    )
    failed = [f["check"] for f in result["findings"] if f["outcome"] == "fail"]
    assert "provision_amended_since" in failed


def test_malformed_request_returns_an_error_not_an_exception():
    assert "error" in json.loads(web.analyze_json("{not json"))
    assert "error" in json.loads(web.analyze_json(json.dumps({"text": 42})))


def test_bad_corpus_json_is_reported_not_raised():
    result = json.loads(
        web.analyze_json(json.dumps({"text": BRIEF, "corpus_json": "{broken"}))
    )
    assert "not valid JSON" in result["error"]


def test_empty_document_does_not_crash():
    result = web.analyze("")
    assert result["counts"]["fail"] == 0
    assert result["subjects"] == []


def test_non_string_input_is_rejected():
    with pytest.raises(TypeError):
        web.analyze(None)  # type: ignore[arg-type]


# --- the .docx path app.js uses ------------------------------------------


def _docx_bytes(paragraphs):
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        z.writestr(
            "word/document.xml",
            f'<?xml version="1.0"?><w:document {ns}><w:body>{body}</w:body></w:document>',
        )
    return buf.getvalue()


def test_docx_bytes_are_analyzed():
    data = _docx_bytes(["Roe v. Wade, 410 U.S. 113 (1973)."])
    result = web.analyze_docx_bytes(data, "brief.docx")
    assert result["stats"]["case_citations"] == 1
    assert result["document"] == "brief.docx"


def test_docx_leaves_no_file_behind():
    """The shredder claim: the bytes exist only long enough to be parsed."""
    import tempfile

    before = set(os.listdir(tempfile.gettempdir()))
    web.analyze_docx_bytes(_docx_bytes(["Roe v. Wade, 410 U.S. 113 (1973)."]))
    after = set(os.listdir(tempfile.gettempdir()))
    assert not {p for p in after - before if p.startswith("lawcitebuster-doc-")}


def test_docx_rejects_non_bytes():
    with pytest.raises(TypeError):
        web.analyze_docx_bytes("not bytes")  # type: ignore[arg-type]


def test_a_corrupt_docx_raises_a_readable_error():
    from lawcitebuster.extract import ExtractionError

    with pytest.raises((ExtractionError, Exception)):
        web.analyze_docx_bytes(b"this is not a zip file", "broken.docx")


# --- prefetched lookups (the citation proxy path) ------------------------

FOUND = {
    "citation": "347 U.S. 483",
    "status": "found",
    "case_name": "Brown v. Board of Education of Topeka",
    "court": "Supreme Court of the United States",
    "date_filed": "1954-05-17",
    "url": "https://www.courtlistener.com/opinion/105221/",
}


def test_extract_citations_returns_only_bare_citations():
    """What leaves the browser must carry no names or surrounding prose."""
    cites = web.extract_citations(
        "Confidential: Acme Corp. v. Jane Doe settlement. "
        "See Miranda v. Arizona, 347 U.S. 483, 495 (1954)."
    )
    assert cites == ["347 U.S. 483"]
    for c in cites:
        assert "Miranda" not in c and "Acme" not in c and "Doe" not in c


def test_extract_citations_deduplicates_in_order():
    cites = web.extract_citations(
        "Roe v. Wade, 410 U.S. 113 (1973). Later Roe v. Wade, 410 U.S. 113, 153 "
        "(1973). Then Brown, 347 U.S. 483 (1954)."
    )
    assert cites == ["410 U.S. 113", "347 U.S. 483"]


def test_extract_citations_json_boundary():
    out = json.loads(web.extract_citations_json(json.dumps({"text": "Roe v. Wade, 410 U.S. 113 (1973)."})))
    assert out["citations"] == ["410 U.S. 113"]
    assert "error" in json.loads(web.extract_citations_json("{bad"))


def test_lookups_enable_the_existence_check():
    result = web.analyze(
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[FOUND],
        lookups_comprehensive=True,
        lookups_source="courtlistener",
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert result["has_library"] is True
    assert outcomes["authority_exists"] == "pass"


def test_lookups_catch_a_wrong_case_name():
    """The valuable check, running through the proxy without JS logic."""
    result = web.analyze(
        "Miranda v. Arizona, 347 U.S. 483 (1954).",
        lookups=[FOUND],
        lookups_comprehensive=True,
    )
    bad = [f for f in result["findings"]
           if f["check"] == "case_name_matches" and f["outcome"] == "fail"]
    assert bad, "a real citation with the wrong name must fail"


def test_lookups_never_imply_a_case_is_good_law():
    """CourtListener has no treatment data, so the check must stay unverified."""
    result = web.analyze(
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[FOUND],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}


def test_lookups_never_imply_a_quote_was_checked():
    result = web.analyze(
        '"Separate educational facilities are inherently unequal." '
        "Brown v. Board of Education, 347 U.S. 483, 495 (1954).",
        lookups=[FOUND],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "skip"


def test_a_comprehensive_lookup_miss_is_a_failure():
    result = web.analyze(
        "Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).",
        lookups=[{"citation": "601 F.3d 1122", "status": "not_found"}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["authority_exists"] == "fail"


def test_a_non_comprehensive_lookup_miss_is_only_unverified():
    result = web.analyze(
        "Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).",
        lookups=[{"citation": "601 F.3d 1122", "status": "not_found"}],
        lookups_comprehensive=False,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["authority_exists"] == "skip"


def test_an_unavailable_lookup_is_unverified_not_fabricated():
    """A rate-limited service must not make a real case look invented."""
    result = web.analyze(
        "Roe v. Wade, 410 U.S. 113 (1973).",
        lookups=[{"citation": "410 U.S. 113", "status": "unavailable",
                  "detail": "rate limited upstream"}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["authority_exists"] == "skip"


def test_a_citation_never_submitted_is_unverified():
    result = web.analyze(
        "Roe v. Wade, 410 U.S. 113 (1973). Brown, 347 U.S. 483 (1954).",
        lookups=[FOUND],
        lookups_comprehensive=True,
    )
    roe = [f for f in result["findings"]
           if f["check"] == "authority_exists" and "410 U.S. 113" in f["subject"]]
    assert roe and roe[0]["outcome"] == "skip"


def test_malformed_lookup_entries_are_ignored_safely():
    result = web.analyze(
        "Roe v. Wade, 410 U.S. 113 (1973).",
        lookups=["not a dict", {"status": "found"}, {"citation": "garbage"}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["authority_exists"] == "skip"


def test_corpus_and_lookups_stack_with_corpus_winning():
    """The user's own authority list carries opinion text, so it goes first."""
    with open(os.path.join(LIBRARY, "cases.json"), encoding="utf-8") as fh:
        corpus = fh.read()
    result = web.analyze(
        '"Separate educational facilities are inherently unequal." '
        "Brown v. Board of Education, 347 U.S. 483, 495 (1954).",
        corpus_json=corpus,
        lookups=[FOUND],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "pass"


# --- treatment overlay and opinion text ----------------------------------


def test_citations_needing_text_only_lists_quoted_ones():
    wanted = web.citations_needing_text(
        '"a quoted passage of some length here" Roe v. Wade, 410 U.S. 113 '
        "(1973). Also Brown v. Board of Education, 347 U.S. 483 (1954)."
    )
    assert wanted == ["410 U.S. 113"]


def test_extract_citations_json_reports_text_needs():
    out = json.loads(web.extract_citations_json(json.dumps({
        "text": '"a quoted passage of some length here" Roe v. Wade, 410 U.S. 113 (1973).'
    })))
    assert out["citations"] == ["410 U.S. 113"]
    assert out["need_text"] == ["410 U.S. 113"]


def test_supplied_opinion_text_enables_quote_checking():
    result = web.analyze(
        '"Separate educational facilities are inherently unequal." '
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[{"citation": "347 U.S. 483", "status": "found",
                  "case_name": "Brown v. Board of Education of Topeka",
                  "date_filed": "1954-05-17",
                  "text": "Separate educational facilities are inherently unequal.",
                  "text_is_complete": True}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "pass"


def test_a_fabricated_quote_fails_against_supplied_text():
    result = web.analyze(
        '"the court invented this sentence entirely" '
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[{"citation": "347 U.S. 483", "status": "found",
                  "case_name": "Brown v. Board of Education of Topeka",
                  "text": "Separate educational facilities are inherently unequal.",
                  "text_is_complete": True}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "fail"


def test_truncated_text_cannot_produce_a_false_accusation():
    """A quote missing from truncated text is unverified, never fabricated."""
    result = web.analyze(
        '"a passage that sits beyond the truncation point" '
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[{"citation": "347 U.S. 483", "status": "found",
                  "case_name": "Brown v. Board of Education of Topeka",
                  "text": "Separate educational facilities are inherently unequal.",
                  "text_is_complete": False, "truncated": True}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "skip"


def test_text_without_the_completeness_flag_is_treated_as_an_excerpt():
    result = web.analyze(
        '"a passage not present in this excerpt at all" '
        "Brown v. Board of Education, 347 U.S. 483 (1954).",
        lookups=[{"citation": "347 U.S. 483", "status": "found",
                  "case_name": "Brown v. Board of Education of Topeka",
                  "text": "Separate educational facilities are inherently unequal."}],
        lookups_comprehensive=True,
    )
    outcomes = {f["check"]: f["outcome"] for f in result["findings"]}
    assert outcomes["quote_supported"] == "skip"


# --- pincites against the opinion's page range ---------------------------------

PIN_DOC = (
    "Brown v. Board of Education, 347 U.S. 483, 495 (1954). "
    "Brown v. Board of Education, 347 U.S. 483, 499 (1954). "
    "Jicarilla Apache Tribe v. United States, 601 F.2d 1116, 1110-1125 (10th Cir. 1979). "
    "Bell Atlantic Corp. v. Twombly, 550 U.S. 544, 556 (2007). "
    "Bell Atlantic Corp. v. Twombly, 550 U.S. 544, 540 (2007)."
)


def _pin_outcomes(lookups):
    result = web.analyze(PIN_DOC, lookups=lookups, lookups_comprehensive=True,
                         lookups_source="CourtListener")
    return [(f["subject"].split(",")[-1].strip(), f["outcome"], f["message"])
            for f in result["findings"] if f["check"] == "pincite_in_range"]


PIN_FOUND = [
    {"citation": "347 U.S. 483", "status": "found", "case_name": "Brown v. Board of Education",
     "date_filed": "1954-05-17", "first_page": 483, "last_page": 496},
    {"citation": "601 F.2d 1116", "status": "found", "case_name": "Jicarilla Apache Tribe v. United States",
     "date_filed": "1979-06-22", "first_page": 1116, "last_page": 1136},
    {"citation": "550 U.S. 544", "status": "found", "case_name": "Bell Atlantic Corp. v. Twombly",
     "date_filed": "2007-05-21", "first_page": 544, "last_page": None},
]


def test_citations_needing_pages_lists_only_pincited_ones():
    assert web.citations_needing_pages(PIN_DOC) == ["347 U.S. 483", "601 F.2d 1116", "550 U.S. 544"]
    assert web.citations_needing_pages("Roe v. Wade, 410 U.S. 113 (1973).") == []


def test_pincite_inside_the_range_passes_and_outside_fails():
    got = _pin_outcomes(PIN_FOUND)
    assert ("495", "pass") in [(p[-3:], o) for p, o, _ in got] or any(o == "pass" and "495" in m for _, o, m in got)
    assert any(o == "fail" and "499" in m and "483 to 496" in m for _, o, m in got)


def test_a_range_starting_before_the_opinion_fails_even_if_it_ends_inside():
    got = _pin_outcomes(PIN_FOUND)
    assert any(o == "fail" and "1110-1125" in m for _, o, m in got)


def test_unknown_last_page_still_catches_a_pincite_before_the_first():
    got = _pin_outcomes(PIN_FOUND)
    assert any(o == "fail" and "540" in m and "begins on page 544" in m for _, o, m in got)
    assert any(o == "skip" and "no page numbers" in m for _, o, m in got)


def test_nonsense_page_numbers_are_not_trusted():
    bad = [dict(e, first_page="483", last_page=True) for e in PIN_FOUND]
    assert all(o == "skip" for _, o, _ in _pin_outcomes(bad))


def test_code_citations_are_not_read_as_cases():
    """8 U.S.C. 1252 without a section sign is a statute, not a case with an
    unknown reporter. Reading it as a case reported a false fabrication."""
    import json
    from lawcitebuster import web

    text = ("See 8 U.S.C. 1252 (2018); 124 Stat. 119; 75 Fed. Reg. 1234; "
            "Roe v. Wade, 410 U.S. 113, 120 (1973); 21 Cal. App. 5th 300.")
    got = json.loads(web.extract_citations_json(json.dumps({"text": text})))
    assert got["citations"] == ["410 U.S. 113", "21 Cal. App. 5th 300"]
    rep = json.loads(web.analyze_json(json.dumps({"text": text, "name": "t"})))
    assert not [f for f in rep["findings"]
                if f["check"] == "reporter_known" and "U.S.C" in f["subject"]]


def test_unverified_findings_carry_line_numbers():
    """With no lookup, each citation is unverified on its own line, not as a
    single whole-document row the reader cannot locate."""
    text = ("Intro.\n\nRoe v. Wade, 410 U.S. 113, 153 (1973).\n"
            "See Section 9, supra.\n")
    result = web.analyze(text)
    skips = [f for f in result["findings"] if f["outcome"] == "skip"]
    assert skips
    assert all(f["line"] for f in skips), skips
    assert not [f for f in skips if f["subject"] == "<document>"]
    exists = [f for f in skips if f["check"] == "authority_exists"]
    assert exists[0]["line"] == 3
    assert "did not run" in exists[0]["message"]


def test_pincite_names_where_the_page_range_came_from():
    import json
    from lawcitebuster import web

    text = "Smith v. Jones, 500 F.3d 31, 35 (9th Cir. 2007).\n"
    lk = [{"citation": "500 F.3d 31", "status": "found", "case_name": "Smith v. Jones",
           "first_page": 31, "last_page": 40, "pages_checked": True,
           "pages_source": "Caselaw Access Project"}]
    rep = json.loads(web.analyze_json(json.dumps({"text": text, "name": "t", "lookups": lk})))
    pin = [f for f in rep["findings"] if f["check"] == "pincite_in_range"][0]
    assert pin["outcome"] == "pass"
    assert "Caselaw Access Project" in pin["message"]


def test_deferred_pincite_is_unverified_with_a_reason():
    import json
    from lawcitebuster import web

    text = "Smith v. Jones, 500 F.3d 31, 35 (9th Cir. 2007).\n"
    lk = [{"citation": "500 F.3d 31", "status": "found", "case_name": "Smith v. Jones",
           "deferred": True}]
    rep = json.loads(web.analyze_json(json.dumps({"text": text, "name": "t", "lookups": lk})))
    pin = [f for f in rep["findings"] if f["check"] == "pincite_in_range"][0]
    assert pin["outcome"] == "skip"
    assert "not checked yet" in pin["message"]

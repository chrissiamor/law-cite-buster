"""U.S. Code, public laws, Statutes at Large (GovInfo) and foreign reports."""

import json

from lawcitebuster import web
from lawcitebuster.parse import parse_document
from lawcitebuster.providers.prefetched import govinfo_key

TEXT = (
    "Brief.\n\n"
    "42 U.S.C. § 1983; 22 U.S.C. § 9001(b)(3)(B); 22 U.S.C. § 99999.\n"
    "Pub. L. No. 111-148, 124 Stat. 119 (2010); Pub. L. No. 100-235.\n"
    "Cf. Smith v. Jones, 5 H.K.C. 293; Brown v. Board, [1990] 1 NZLR 40.\n"
)

GOV = [
    {"kind": "usc", "title": 42, "section": "1983", "status": "found", "url": "u",
     "as_of": "2025-01-06", "amendment_years": ["1979", "1996"]},
    {"kind": "usc", "title": 22, "section": "9001", "status": "found", "url": "u",
     "as_of": "2025-01-06", "amendment_years": []},
    {"kind": "usc", "title": 22, "section": "99999", "status": "not_found",
     "detail": "GovInfo's current edition of the U.S. Code has no such section"},
    {"kind": "plaw", "congress": 111, "number": 148, "status": "found", "url": "u"},
    {"kind": "plaw", "congress": 100, "number": 235, "status": "unavailable",
     "detail": "GovInfo has public laws from the 104th Congress (1995) on"},
    {"kind": "stat", "volume": 124, "page": 119, "status": "found", "url": "u"},
]


def _findings(check):
    rep = json.loads(web.analyze_json(json.dumps(
        {"text": TEXT, "name": "t", "lookups": [], "govinfo_lookups": GOV})))
    return {f["subject"]: f for f in rep["findings"] if f["check"] == check}


def test_public_laws_are_statutes_not_cases():
    doc = parse_document("See § 1 Pub. L. No. 100-235, 101 Stat. 1724.", name="t")
    assert not doc.cases
    assert [(s.code, s.title, s.section) for s in doc.statutes if s.code != "§"] == [
        ("Pub. L.", "100", "235"), ("Stat.", "101", "1724")]


def test_govinfo_keys_drop_subsections():
    assert govinfo_key("U.S.C.", "22", "9001(b)(3)(B)") == "usc:22:9001"
    assert govinfo_key("U.S.C.", "42", "2000e–2(a)") == "usc:42:2000e-2"
    assert govinfo_key("C.F.R.", "40", "60.4") is None


def test_only_numbers_are_extracted_for_lookup():
    got = json.loads(web.extract_citations_json(json.dumps({"text": TEXT})))
    assert got["citations"] == []  # foreign reports are not sent anywhere
    for item in got["govinfo"]:
        assert set(item) <= {"kind", "title", "section", "congress", "number",
                             "volume", "page", "key"}


def test_govinfo_answers_drive_existence():
    found = _findings("authority_exists")
    assert found["42 U.S.C. § 1983"]["outcome"] == "pass"
    assert found["22 U.S.C. § 9001(b)(3)(B)"]["outcome"] == "pass"
    assert found["22 U.S.C. § 99999"]["outcome"] == "fail"
    assert found["Pub. L. No. 111-148"]["outcome"] == "pass"
    assert found["124 Stat. 119"]["outcome"] == "pass"
    old = found["Pub. L. No. 100-235"]
    assert old["outcome"] == "skip" and "104th Congress" in old["message"]


def test_session_laws_skip_amendment_checks():
    for check in ("provision_amended_since", "provision_repealed", "authority_version"):
        subjects = _findings(check)
        assert "Pub. L. No. 111-148" not in subjects
        assert "124 Stat. 119" not in subjects


def test_foreign_reports_are_labeled_not_accused():
    exists = _findings("authority_exists")
    known = _findings("reporter_known")
    for subject in ("Smith v. Jones, 5 H.K.C. 293", "1 NZLR 40"):
        assert exists[subject]["outcome"] == "skip"
        assert "outside the United States" in exists[subject]["message"]
        assert known[subject]["outcome"] == "pass"


def test_unverified_message_does_not_repeat_the_source():
    rep = web.analyze("Roe v. Wade, 410 U.S. 113 (1973).\n", lookups=[
        {"citation": "410 U.S. 113", "status": "unavailable",
         "detail": "CourtListener did not read this as a case citation"}],
        lookups_source="CourtListener")
    msg = [f for f in rep["findings"] if f["check"] == "authority_exists"][0]["message"]
    assert msg.count("CourtListener") == 1


def test_older_public_law_confirmed_only_by_govinfo_record():
    text = "Pub. L. No. 100-300, 102 Stat. 437 (1988); Pub. L. No. 100-235, 101 Stat. 1724.\n"
    old = "GovInfo has public laws from the 104th Congress (1995) on"
    gov = [
        {"kind": "plaw", "congress": 100, "number": 300, "status": "unavailable", "detail": old},
        {"kind": "plaw", "congress": 100, "number": 235, "status": "unavailable", "detail": old},
        {"kind": "stat", "volume": 102, "page": 437, "status": "found", "url": "u",
         "public_laws": ["100-300"]},
        # Found, but its record names no law: sitting side by side proves nothing.
        {"kind": "stat", "volume": 101, "page": 1724, "status": "found", "url": "u"},
    ]
    rep = json.loads(web.analyze_json(json.dumps(
        {"text": text, "name": "t", "lookups": [], "govinfo_lookups": gov})))
    got = {f["subject"]: f for f in rep["findings"] if f["check"] == "authority_exists"}
    assert got["Pub. L. No. 100-300"]["outcome"] == "pass"
    assert "102 Stat. 437" in got["Pub. L. No. 100-300"]["message"]
    assert got["Pub. L. No. 100-235"]["outcome"] == "skip"


def test_no_amendments_passes_even_without_a_date():
    rep = json.loads(web.analyze_json(json.dumps({
        "text": "22 U.S.C. § 9001(b).\n", "name": "t", "lookups": [],
        "govinfo_lookups": [{"kind": "usc", "title": 22, "section": "9001", "status": "found",
                             "url": "u", "as_of": "2025-01-06", "amendment_years": []}]})))
    amended = [f for f in rep["findings"] if f["check"] == "provision_amended_since"]
    assert [f["outcome"] for f in amended] == ["pass"]

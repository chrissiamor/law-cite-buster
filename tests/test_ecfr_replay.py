"""eCFR answers replayed through the check suite.

The proxy returns each C.F.R. section's amendment history as eCFR records it.
These tests pin down what the temporal checks make of that, and above all what
they make of an answer that is missing, partial or nonsense: a provision that
could not be checked must never report as checked.
"""
import json

from lawcitebuster.parse import parse_document
from lawcitebuster.providers.prefetched import (
    PrefetchedStatuteProvider,
    cfr_base_section,
)
from lawcitebuster.web import analyze_json, extract_cfr, cfr_needing_text

DOC = (
    "Dated: March 1, 2020.\n\n"
    "The facility must comply with 40 C.F.R. § 60.4(b), which provides that "
    '"All requests, reports, applications, submittals, and other communications '
    'shall be submitted in duplicate." See also 21 C.F.R. § 101.9 and 42 U.S.C. § 7401.'
)
CURRENT = (
    "§ 60.4 Address. (a) All requests, reports, applications, submittals, and "
    "other communications shall be submitted in duplicate."
)


def V(date, substantive=True, removed=False):
    return {"date": date, "substantive": substantive, "removed": removed}


def run(statutes, text=DOC):
    rep = json.loads(analyze_json(json.dumps(
        {"text": text, "name": "d", "all_checks": True, "statute_lookups": statutes}
    )))
    return {
        (f["check"], f["subject"]): f["outcome"]
        for f in rep["findings"]
    }, rep


def outcome(found, check, subject_prefix):
    hits = [o for (c, s), o in found.items() if c == check and s.startswith(subject_prefix)]
    assert len(hits) == 1, (check, subject_prefix, found)
    return hits[0]


# --- extraction: the complete list of what would leave the browser -----------

def test_extract_cfr_drops_paragraphs_and_other_codes():
    got = extract_cfr(DOC)
    assert got == [
        {"title": 40, "section": "60.4", "cite": "40 C.F.R. § 60.4"},
        {"title": 21, "section": "101.9", "cite": "21 C.F.R. § 101.9"},
    ]


def test_section_identifiers_with_internal_parentheses_survive():
    assert cfr_base_section("60.4(b)") == "60.4"
    assert cfr_base_section("101.9(c)(2)(ii)") == "101.9"
    assert cfr_base_section("1.501(c)(3)-1") == "1.501(c)(3)-1"


def test_quote_hanging_off_a_regulation_asks_for_its_text():
    assert cfr_needing_text(DOC) == ["40:60.4"]


# --- attribution --------------------------------------------------------------

def test_signalled_following_citation_does_not_take_the_quote():
    quote = parse_document(DOC, name="x").quotes[0]
    assert quote.attributed_to.label.startswith("40 C.F.R. § 60.4")


def test_unsignalled_following_citation_still_wins():
    text = 'The rule is plain: "the right of privacy is broad enough to encompass it." Roe v. Wade, 410 U.S. 113, 153 (1973).'
    quote = parse_document(text, name="x").quotes[0]
    assert "410 U.S. 113" in quote.attributed_to.label


# --- found ---------------------------------------------------------------------

def test_amendment_after_the_document_date_fails():
    found, _ = run([
        {"title": 40, "section": "60.4", "status": "found", "as_of": "2026-11-27",
         "text": CURRENT, "text_is_complete": True,
         "versions": [V("2016-10-31"), V("2019-06-01"), V("2021-04-15"), V("2026-01-20")]},
    ])
    assert outcome(found, "provision_amended_since", "40 C.F.R.") == "fail"
    assert outcome(found, "provision_repealed", "40 C.F.R.") == "pass"


def test_no_amendment_since_the_document_date_passes():
    found, _ = run([
        {"title": 21, "section": "101.9", "status": "found", "as_of": "2026-11-27",
         "versions": [V("2016-12-01"), V("2018-01-01")]},
    ])
    assert outcome(found, "provision_amended_since", "21 C.F.R.") == "pass"


def test_start_of_ecfr_history_is_not_an_amendment():
    # eCFR's history begins in 2017. A document dated before that must not be
    # told the provision changed on the day the record happens to start.
    text = "Dated: June 1, 2015.\n\nSee 21 C.F.R. § 101.9."
    found, _ = run([
        {"title": 21, "section": "101.9", "status": "found", "as_of": "2026-11-27",
         "versions": [V("2016-12-01")]},
    ], text=text)
    assert outcome(found, "provision_amended_since", "21 C.F.R.") == "pass"


def test_editorial_versions_are_not_amendments():
    found, _ = run([
        {"title": 21, "section": "101.9", "status": "found", "as_of": "2026-11-27",
         "versions": [V("2016-12-01"), V("2023-02-01", substantive=False)]},
    ])
    assert outcome(found, "provision_amended_since", "21 C.F.R.") == "pass"


def test_removed_section_reports_repealed():
    found, _ = run([
        {"title": 40, "section": "60.4", "status": "found", "as_of": "2026-11-27",
         "versions": [V("2016-10-31"), V("2024-05-01", removed=True)]},
    ])
    assert outcome(found, "provision_repealed", "40 C.F.R.") == "fail"


# --- not found, unavailable, nonsense ------------------------------------------

def test_section_ecfr_does_not_have_fails_existence():
    found, _ = run([{"title": 40, "section": "60.4", "status": "not_found"}])
    assert outcome(found, "authority_exists", "40 C.F.R.") == "fail"


def test_unavailable_lookup_stays_unverified():
    found, _ = run([{"title": 40, "section": "60.4", "status": "unavailable",
                     "detail": "rate limited upstream"}])
    assert outcome(found, "authority_exists", "40 C.F.R.") == "skip"
    assert not any(c == "provision_amended_since" and o == "pass" for (c, _), o in found.items())


def test_garbled_answers_are_ignored_not_believed():
    found, _ = run([{"title": "x", "section": "!!"}, "junk", {"status": "found"}])
    assert not any(o == "pass" and s.startswith(("40 C.F.R.", "21 C.F.R."))
                   for (c, s), o in found.items()
                   if c in ("provision_amended_since", "provision_repealed"))


def test_found_without_a_dated_history_is_not_trusted():
    provider = PrefetchedStatuteProvider([
        {"title": 40, "section": "60.4", "status": "found", "as_of": "2026-11-27", "versions": []},
    ])
    assert not provider.lookup_statute("C.F.R.", "40", "60.4").found


def test_united_states_code_is_unavailable_not_absent():
    provider = PrefetchedStatuteProvider([])
    result = provider.lookup_statute("U.S.C.", "42", "7401")
    assert result.status.name == "UNAVAILABLE"

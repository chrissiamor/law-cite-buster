"""Check-level tests, including the three-valued outcome contract."""

from __future__ import annotations

import os

import pytest

import lawcitebuster
from lawcitebuster.core import Outcome
from lawcitebuster.parse import parse_document

LIBRARY = os.path.join(os.path.dirname(__file__), "..", "examples", "library")


def run(text: str, **kwargs):
    kwargs.setdefault("all_checks", True)
    return lawcitebuster.bust(text, **kwargs)


def outcomes(report, check: str) -> list[Outcome]:
    return [f.outcome for f in report.findings if f.check == check]


def assert_has(report, check: str, outcome: Outcome):
    got = outcomes(report, check)
    assert outcome in got, f"{check}: expected {outcome}, got {got}"


# --- offline format checks ----------------------------------------------


def test_invented_reporter_fails():
    r = run("Fake v. Case, 12 Zz. Rptr. 99 (2020).")
    assert_has(r, "reporter_known", Outcome.FAIL)


def test_real_reporter_passes():
    r = run("Roe v. Wade, 410 U.S. 113 (1973).")
    assert_has(r, "reporter_known", Outcome.PASS)


def test_series_predates_the_cited_year():
    r = run("Smith v. Jones, 601 F.2d 1122 (9th Cir. 2019).")
    assert_has(r, "series_year_consistent", Outcome.FAIL)
    finding = next(
        f for f in r.findings
        if f.check == "series_year_consistent" and f.outcome is Outcome.FAIL
    )
    assert "F.3d" in (finding.suggestion or ""), "should suggest the right series"


def test_series_within_its_years_passes():
    r = run("Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).")
    assert_has(r, "series_year_consistent", Outcome.PASS)


def test_implausible_volume_fails():
    r = run("United States v. Fictitious, 1200 U.S. 45 (2020).")
    assert_has(r, "volume_plausible", Outcome.FAIL)


def test_district_court_in_a_circuit_reporter_fails():
    r = run("Doe v. Roe, 892 F. Supp. 3d 445 (2d Cir. 2021).")
    assert_has(r, "court_reporter_consistent", Outcome.FAIL)


def test_circuit_court_in_us_reports_fails():
    r = run("Doe v. Roe, 410 U.S. 113 (9th Cir. 1973).")
    assert_has(r, "court_reporter_consistent", Outcome.FAIL)


def test_early_federal_reporter_may_carry_district_cases():
    """F. and F.2d did publish district court opinions before 1932."""
    r = run("Doe v. Roe, 30 F.2d 100 (S.D.N.Y. 1929).")
    assert Outcome.FAIL not in outcomes(r, "court_reporter_consistent")


def test_pincite_before_the_first_page_fails():
    r = run("Roe v. Wade, 410 U.S. 113, 99 (1973).")
    assert_has(r, "pincite_sane", Outcome.FAIL)


def test_future_decision_year_fails():
    r = run("Dated: March 14, 2026\n\nAlpha v. Beta, 600 U.S. 1 (2031).")
    assert_has(r, "year_not_future", Outcome.FAIL)


def test_one_citation_two_case_names_fails():
    r = run(
        "Miranda v. Arizona, 347 U.S. 483 (1954). See also "
        "Brown v. Board of Education, 347 U.S. 483 (1954)."
    )
    assert_has(r, "citation_consistency", Outcome.FAIL)


def test_consistent_repeated_citation_passes():
    r = run(
        "Roe v. Wade, 410 U.S. 113 (1973). Later, Roe v. Wade, 410 U.S. 113, "
        "153 (1973)."
    )
    assert Outcome.FAIL not in outcomes(r, "citation_consistency")


def test_id_without_an_antecedent_fails():
    r = run("Id. at 445. The claim therefore fails.")
    assert_has(r, "short_form_antecedent", Outcome.FAIL)


def test_id_after_a_full_citation_passes():
    r = run("Roe v. Wade, 410 U.S. 113 (1973). Id. at 153.")
    assert_has(r, "short_form_antecedent", Outcome.PASS)


# --- the central honesty contract ---------------------------------------


def test_without_a_library_existence_is_unverified_not_passed():
    """A citation nobody checked must never be reported as valid."""
    r = run("Roe v. Wade, 410 U.S. 113 (1973).")
    assert outcomes(r, "authority_exists") == [Outcome.SKIP]
    assert r.verdict() != "BUSTED"
    assert r.verdict(strict=True) == "UNVERIFIED"
    assert r.exit_code(strict=True) == 1


def test_a_non_comprehensive_corpus_cannot_call_a_citation_fake(tmp_path):
    """A thin corpus yields UNVERIFIED, never a fabrication finding."""
    import json

    (tmp_path / "cases.json").write_text(
        json.dumps([{"cite": "410 U.S. 113", "case_name": "Roe v. Wade"}])
    )
    r = run("Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).", corpus=str(tmp_path))
    assert outcomes(r, "authority_exists") == [Outcome.SKIP]


def test_a_comprehensive_corpus_may_call_a_citation_fake():
    r = run("Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).", corpus=LIBRARY)
    assert_has(r, "authority_exists", Outcome.FAIL)


# --- library-backed checks ----------------------------------------------


def test_real_citation_is_found():
    r = run("Roe v. Wade, 410 U.S. 113 (1973).", corpus=LIBRARY)
    assert_has(r, "authority_exists", Outcome.PASS)


def test_parallel_citation_resolves():
    r = run("Roe v. Wade, 93 S. Ct. 705 (1973).", corpus=LIBRARY)
    assert_has(r, "authority_exists", Outcome.PASS)


def test_wrong_case_name_at_a_real_citation_fails():
    r = run("Miranda v. Arizona, 347 U.S. 483 (1954).", corpus=LIBRARY)
    assert_has(r, "case_name_matches", Outcome.FAIL)


def test_case_name_variants_still_match():
    r = run(
        "Brown v. Board of Education of Topeka, 347 U.S. 483 (1954).",
        corpus=LIBRARY,
    )
    assert_has(r, "case_name_matches", Outcome.PASS)


def test_wrong_year_fails():
    r = run("Roe v. Wade, 410 U.S. 113 (1966).", corpus=LIBRARY)
    assert_has(r, "year_matches", Outcome.FAIL)


def test_pincite_outside_the_opinion_fails():
    r = run("Anderson v. Liberty Lobby, Inc., 477 U.S. 242, 299 (1986).", corpus=LIBRARY)
    assert_has(r, "pincite_in_range", Outcome.FAIL)


def test_pincite_inside_the_opinion_passes():
    r = run("Celotex Corp. v. Catrett, 477 U.S. 317, 325 (1986).", corpus=LIBRARY)
    assert_has(r, "pincite_in_range", Outcome.PASS)


# --- quotations ----------------------------------------------------------


def test_accurate_quotation_passes():
    r = run(
        '"To survive a motion to dismiss, a complaint must contain sufficient '
        'factual matter, accepted as true, to state a claim to relief that is '
        'plausible on its face." Ashcroft v. Iqbal, 556 U.S. 662, 678 (2009).',
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.PASS)


def test_fabricated_quotation_fails():
    r = run(
        '"summary judgment is a disfavored procedural shortcut that must be '
        'denied whenever any dispute of fact is colorably asserted." '
        "Anderson v. Liberty Lobby, Inc., 477 U.S. 242 (1986).",
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.FAIL)


def test_slightly_altered_quotation_warns_rather_than_failing():
    r = run(
        '"The burden on the moving party may be discharged by showing, that '
        "is, pointing out to the district court, that there is an absence of "
        'evidence to support the non-moving party\'s case." '
        "Celotex Corp. v. Catrett, 477 U.S. 317, 325 (1986).",
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.WARN)


def test_quotation_against_an_excerpt_is_unverified_not_failed():
    """A miss against a partial text is not evidence of a bad quote."""
    r = run(
        '"does not impose a probability requirement at the pleading stage." '
        "Bell Atlantic Corp. v. Twombly, 550 U.S. 544, 556 (2007).",
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.SKIP)


def test_quotation_with_an_internal_ellipsis_passes():
    r = run(
        '"a complaint must contain sufficient factual matter ... to state a '
        'claim to relief that is plausible on its face." '
        "Ashcroft v. Iqbal, 556 U.S. 662, 678 (2009).",
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.PASS)


def test_quotation_with_bracketed_alteration_passes():
    r = run(
        '"[a] complaint must contain sufficient factual matter, accepted as '
        'true, to state a claim to relief that is plausible on its face." '
        "Ashcroft v. Iqbal, 556 U.S. 662, 678 (2009).",
        corpus=LIBRARY,
    )
    assert Outcome.FAIL not in outcomes(r, "quote_supported")


def test_unattributed_quotation_warns():
    r = run(
        'The court said "this is a long quotation with no citation anywhere '
        'near it at all in the document".'
    )
    assert_has(r, "quote_attributed", Outcome.WARN)


def test_real_quote_can_pass_while_the_attribution_fails():
    """The quote is genuine; the case name on it is not."""
    r = run(
        '"Separate educational facilities are inherently unequal." '
        "Miranda v. Arizona, 347 U.S. 483, 495 (1954).",
        corpus=LIBRARY,
    )
    assert_has(r, "quote_supported", Outcome.PASS)
    assert_has(r, "case_name_matches", Outcome.FAIL)


# --- internal consistency -----------------------------------------------


def test_dangling_section_reference_fails():
    r = run(
        "Section 1. Scope\n\n1.1 Terms.\n\nSection 2. Duties\n\n"
        "2.1 Except as set out in Section 7.4, the parties agree."
    )
    assert_has(r, "cross_refs_resolve", Outcome.FAIL)


def test_missing_exhibit_fails():
    r = run("1.1 See Exhibit B.\n\nExhibit A\n\nNotices.")
    assert_has(r, "cross_refs_resolve", Outcome.FAIL)


def test_references_without_any_headings_are_unverified():
    r = run("As discussed in Section 4, the claim fails.")
    assert_has(r, "cross_refs_resolve", Outcome.SKIP)


def test_conflicting_definitions_fail():
    r = run(
        '1.1 "Data" means all information.\n\n'
        '2.1 "Data" means only information marked confidential.'
    )
    assert_has(r, "definitions_unique", Outcome.FAIL)


def test_unused_definition_warns():
    r = run('1.1 "Orphan Term" means something never mentioned again.')
    assert_has(r, "defined_terms_used", Outcome.WARN)


def test_used_definition_passes():
    r = run('1.1 "Data" means information.\n\n2.1 Each party protects the Data.')
    assert_has(r, "defined_terms_used", Outcome.PASS)


# --- framework behavior -------------------------------------------------


def test_a_failing_backend_skips_rather_than_killing_the_run():
    class Exploding:
        name = "boom"
        comprehensive = True

        def lookup_case(self, *a):
            raise RuntimeError("backend down")

        def lookup_statute(self, *a):
            raise RuntimeError("backend down")

    from lawcitebuster.checks import select
    from lawcitebuster.core import LawCiteBuster
    from lawcitebuster.providers import Library

    buster = LawCiteBuster(select(all_checks=True), library=Library([Exploding()]))
    report = buster.bust(parse_document("Roe v. Wade, 410 U.S. 113 (1973)."))
    assert outcomes(report, "authority_exists") == [Outcome.SKIP]
    assert "reporter_known" in report.checks_run


def test_clean_document_is_clean():
    r = run(
        "Dated: March 14, 2026\n\n"
        '"To survive a motion to dismiss, a complaint must contain sufficient '
        "factual matter, accepted as true, to state a claim to relief that is "
        'plausible on its face." Ashcroft v. Iqbal, 556 U.S. 662, 678 (2009).',
        corpus=LIBRARY,
    )
    assert not r.failures, [f.message for f in r.failures]
    assert r.verdict() == "CLEAN"
    assert r.exit_code() == 0


def test_unknown_check_name_is_an_error():
    from lawcitebuster.checks import select

    with pytest.raises(ValueError, match="unknown check"):
        select(include=["no_such_check"])


def test_report_serializes():
    r = run("Roe v. Wade, 410 U.S. 113 (1973).", corpus=LIBRARY)
    payload = r.to_dict()
    assert payload["document"]
    assert payload["counts"]["pass"] > 0
    assert all("check" in f for f in payload["findings"])


# --- out-of-date law ----------------------------------------------------


def test_quoting_the_superseded_text_of_a_live_provision_fails():
    """The citation is real and the quote is verbatim -- of the old version."""
    r = run(
        'Discovery is broad: "Relevant information need not be admissible at '
        "the trial if the discovery appears reasonably calculated to lead to "
        'the discovery of admissible evidence." Fed. R. Civ. P. 26(b)(1).',
        corpus=LIBRARY,
    )
    assert_has(r, "quote_is_current_text", Outcome.FAIL)
    finding = next(
        f for f in r.findings
        if f.check == "quote_is_current_text" and f.outcome is Outcome.FAIL
    )
    assert "2015-12-01" in finding.message


def test_quoting_the_current_text_passes():
    r = run(
        'The rule requires discovery to be "proportional to the needs of the '
        'case." Fed. R. Civ. P. 26(b)(1).',
        corpus=LIBRARY,
    )
    assert_has(r, "quote_is_current_text", Outcome.PASS)


def test_quoting_old_text_is_not_also_reported_as_unsupported():
    """quote_supported must defer, or one error reads as two unrelated ones."""
    r = run(
        '"Relevant information need not be admissible at the trial if the '
        "discovery appears reasonably calculated to lead to the discovery of "
        'admissible evidence." Fed. R. Civ. P. 26(b)(1).',
        corpus=LIBRARY,
    )
    assert Outcome.FAIL not in outcomes(r, "quote_supported")


def test_superseded_citation_fails():
    r = run("Plaintiff's claim arises under 42 U.S.C. § 1973.", corpus=LIBRARY)
    assert_has(r, "provision_repealed", Outcome.FAIL)
    finding = next(f for f in r.findings if f.check == "provision_repealed")
    assert "52 U.S.C." in finding.message


def test_amendment_after_the_document_date_fails():
    r = run(
        "Dated: March 14, 2026\n\nNotice is governed by 15 U.S.C. § 8888.",
        corpus=LIBRARY,
    )
    assert_has(r, "provision_amended_since", Outcome.FAIL)
    finding = next(
        f for f in r.findings
        if f.check == "provision_amended_since" and f.outcome is Outcome.FAIL
    )
    assert "2026-07-01" in finding.message


def test_amendment_before_the_document_date_passes():
    r = run(
        "Dated: January 5, 2030\n\nNotice is governed by 15 U.S.C. § 8888.",
        corpus=LIBRARY,
    )
    assert_has(r, "provision_amended_since", Outcome.PASS)


def test_as_of_overrides_the_document_date_for_amendments():
    r = run(
        "Dated: January 5, 2030\n\nNotice is governed by 15 U.S.C. § 8888.",
        corpus=LIBRARY,
        config={"as_of": "2026-01-01"},
    )
    assert_has(r, "provision_amended_since", Outcome.FAIL)


def test_undated_document_is_warned_about_amendments():
    """No date to compare against, but the amendment dates are known: the
    reader is told when it changed, as a warning, not left with nothing."""
    r = run("Notice is governed by 15 U.S.C. § 8888.", corpus=LIBRARY)
    assert_has(r, "provision_amended_since", Outcome.WARN)
    f = [f for f in r.findings if f.check == "provision_amended_since"][0]
    assert "No date was found" in f.message and "Amended" in f.message


def test_amendment_status_is_unverified_when_the_backend_lacks_history():
    """A backend with no version data must not imply the law is current."""
    r = run("Brought under 42 U.S.C. § 1983.", corpus=LIBRARY)
    assert outcomes(r, "provision_amended_since") == [Outcome.SKIP]
    assert outcomes(r, "provision_repealed") == [Outcome.SKIP]


def test_a_quote_attaches_to_the_citation_in_its_own_clause():
    """Regression: "under X, which requires '...'" attaches to X, not to the
    next citation several lines later."""
    from lawcitebuster.parse import parse_document

    doc = parse_document(
        "Plaintiff sues under 15 U.S.C. § 8888, which requires notice "
        '"within sixty days of discovering a qualifying breach."\n\n'
        "Relief is sought under 42 U.S.C. § 1983.",
        use_eyecite=False,
    )
    (q,) = [x for x in doc.quotes if "sixty days" in x.text]
    assert q.attributed_to is not None
    assert "8888" in q.attributed_to.label


def test_negative_treatment_is_not_run():
    """Removed on purpose: no free source can say a case is still good law,
    and the page says it is not a citator. Re-adding it should be deliberate."""
    from lawcitebuster.checks import BY_NAME
    assert "negative_treatment" not in BY_NAME
    r = run("Roe v. Wade, 410 U.S. 113 (1973).", corpus=LIBRARY)
    assert not [f for f in r.findings if f.check == "negative_treatment"]

"""Tests for the optional third-party library bridges.

courts-db and CiteURL are pure Python and are genuinely exercised here.
eyecite needs three C extensions that could not be built in the environment
this was written in, so its bridge is asserted only for graceful degradation:
the package must never be required, and its absence must not change a verdict.

Each test skips rather than fails when its library is absent, so the suite is
green on a bare install and meaningful on a full one.
"""

from __future__ import annotations

import pytest

import lawcitebuster
from lawcitebuster import integrations
from lawcitebuster.core import Outcome

courts_db = pytest.mark.skipif(
    not integrations.courts_db_available(), reason="courts-db not installed"
)
citeurl = pytest.mark.skipif(
    not integrations.citeurl_available(), reason="CiteURL not installed"
)


def outcomes(report, check):
    return [f.outcome for f in report.findings if f.check == check]


# --- graceful degradation (runs either way) ------------------------------


def test_status_reports_what_is_installed():
    s = integrations.status()
    assert set(s) >= {"courts_db", "citeurl", "eyecite", "reporters_db_data"}
    for key in ("courts_db", "citeurl", "eyecite", "reporters_db_data"):
        assert isinstance(s[key], bool), key
    assert isinstance(s["courts_db_entries"], int)
    # Diagnostic keys are strings and appear only when something is inactive.
    if "citeurl_error" in s:
        assert isinstance(s["citeurl_error"], str)
        assert s["citeurl"] is False


def test_no_optional_library_is_ever_required():
    """A bare install must still produce a full report."""
    report = lawcitebuster.bust("Roe v. Wade, 410 U.S. 113 (1973).", all_checks=True)
    assert report.checks_run
    assert report.verdict() in ("CLEAN", "QUESTIONABLE", "UNVERIFIED", "BUSTED")


def test_court_check_skips_when_courts_db_is_absent(monkeypatch):
    """Absent courts-db, the check must report unverified, never pass."""
    monkeypatch.setattr(
        "lawcitebuster.checks.courts.courts_db_available", lambda: False
    )
    report = lawcitebuster.bust(
        "Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).", all_checks=True
    )
    assert outcomes(report, "court_known") == [Outcome.SKIP]


def test_missing_citeurl_leaves_urls_empty(monkeypatch):
    monkeypatch.setattr("lawcitebuster.integrations.citeurl_available", lambda: False)
    report = lawcitebuster.bust("Roe v. Wade, 410 U.S. 113 (1973).", all_checks=True)
    assert all(f.url is None for f in report.findings)


def test_a_broken_link_resolver_cannot_break_a_run(monkeypatch):
    def explode(_citation):
        raise RuntimeError("resolver down")

    monkeypatch.setattr("lawcitebuster.integrations.url_for", explode)
    report = lawcitebuster.bust("Roe v. Wade, 410 U.S. 113 (1973).", all_checks=True)
    assert report.checks_run  # the report still happened


# --- courts-db ------------------------------------------------------------


@courts_db
def test_courts_db_index_is_substantial():
    assert integrations.court_count() > 1500


@courts_db
@pytest.mark.parametrize(
    "abbrev,expected_type",
    [
        ("9th Cir.", "appellate"),
        ("2d Cir.", "appellate"),
        ("D.C. Cir.", "appellate"),
        ("S.D.N.Y.", "trial"),
        ("D. Mass.", "trial"),
        ("N.D. Cal.", "trial"),
    ],
)
def test_real_court_abbreviations_resolve(abbrev, expected_type):
    """These are the forms that actually appear in parentheticals.

    courts-db's own find_court matches full court names and rejects every one
    of these, which is why the bridge indexes citation_string instead.
    """
    assert integrations.resolve_court(abbrev) is not None, abbrev
    assert integrations.court_type(abbrev) == expected_type


@courts_db
@pytest.mark.parametrize(
    "abbrev", ["9th Circ.", "Zz. Cir.", "12th Cir.", "Q.D. Nowhere", ""]
)
def test_invented_courts_do_not_resolve(abbrev):
    assert integrations.resolve_court(abbrev) is None


@courts_db
def test_court_lookup_tolerates_spacing_and_dots():
    assert integrations.resolve_court("9th Cir") is not None
    assert integrations.resolve_court("  9th  Cir.  ") is not None


@courts_db
def test_district_court_in_a_circuit_reporter_fails_on_real_data():
    report = lawcitebuster.bust(
        "Doe v. Roe, 892 F. Supp. 3d 445 (2d Cir. 2021).", all_checks=True
    )
    bad = [
        f for f in report.findings
        if f.check == "court_known" and f.outcome is Outcome.FAIL
    ]
    assert bad
    assert "appellate" in bad[0].message
    assert bad[0].evidence.get("court_id")


@courts_db
def test_a_correct_court_passes():
    report = lawcitebuster.bust(
        "Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).", all_checks=True
    )
    assert Outcome.PASS in outcomes(report, "court_known")


@courts_db
def test_an_unrecognized_court_warns_rather_than_failing():
    """courts-db has gaps, so a miss must not be called an error."""
    report = lawcitebuster.bust(
        "Fake v. Case, 5 F.3d 10 (Zz. Cir. 2001).", all_checks=True
    )
    assert Outcome.WARN in outcomes(report, "court_known")
    assert Outcome.FAIL not in outcomes(report, "court_known")


@courts_db
def test_early_federal_reporter_still_allows_district_courts():
    report = lawcitebuster.bust(
        "Doe v. Roe, 30 F.2d 100 (S.D.N.Y. 1929).", all_checks=True
    )
    assert Outcome.FAIL not in outcomes(report, "court_known")


# --- CiteURL --------------------------------------------------------------


@citeurl
def test_case_citations_resolve_to_a_free_source():
    url = integrations.url_for("410 U.S. 113")
    assert url and url.startswith("https://")


@citeurl
def test_statute_citations_resolve():
    url = integrations.url_for("42 U.S.C. § 1983")
    assert url and "42" in url and "1983" in url


@citeurl
def test_nonsense_citations_resolve_to_nothing():
    assert integrations.url_for("not a citation at all") is None
    assert integrations.url_for("") is None


@citeurl
def test_findings_carry_a_link_to_the_authority():
    report = lawcitebuster.bust(
        "Smith v. Jones, 601 F.2d 1122 (9th Cir. 2019).", all_checks=True
    )
    linked = [f for f in report.findings if f.url]
    assert linked, "findings about a citation should link to it"
    assert all(f.url.startswith("https://") for f in linked)


@citeurl
def test_urls_survive_serialization():
    report = lawcitebuster.bust("Roe v. Wade, 410 U.S. 113 (1973).", all_checks=True)
    payload = report.to_dict()
    assert any(f["url"] for f in payload["findings"])


# --- eyecite --------------------------------------------------------------


def test_eyecite_can_add_citations_but_never_degrade_one():
    """eyecite must be purely additive.

    An earlier version ran eyecite first and let it claim spans. Its
    citations carry a court identifier ("ca9") rather than the parenthetical
    as written, and no parenthetical at all, so every citation it claimed
    arrived without a usable court -- and because the span was taken, the
    tested regex pass never saw it. Both court checks silently degraded from
    FAIL to PASS: a checker calling bad citations fine.

    The original version of this test compared only base citations and so
    passed while that was happening. It now compares every field the checks
    actually read, which is what makes it a guard rather than a formality.
    """
    from lawcitebuster.parse import parse_document

    text = (
        "See Roe v. Wade, 410 U.S. 113, 153 (1973); "
        "Smith v. Jones, 601 F.3d 1122, 1130 (9th Cir. 2010); "
        "Doe v. Roe, 892 F. Supp. 3d 445 (2d Cir. 2021)."
    )
    with_bridge = parse_document(text, use_eyecite=True)
    without = parse_document(text, use_eyecite=False)

    def fields(doc):
        return {
            c.base: (c.court, c.year, c.pincite, c.case_name, c.reporter)
            for c in doc.cases
        }

    a, b = fields(with_bridge), fields(without)
    # eyecite may add citations the regex missed, never remove or weaken one.
    for base, values in b.items():
        assert base in a, f"eyecite lost {base}"
        assert a[base] == values, (
            f"eyecite degraded {base}: {a[base]} != {values}"
        )


def test_court_parentheticals_survive_whichever_parser_runs():
    """The specific regression CI caught, asserted directly."""
    import lawcitebuster
    from lawcitebuster.core import Outcome

    report = lawcitebuster.bust(
        "Doe v. Roe, 892 F. Supp. 3d 445 (2d Cir. 2021).", all_checks=True
    )
    assert Outcome.FAIL in outcomes(report, "court_reporter_consistent"), (
        "a district-court reporter with an appellate parenthetical must fail "
        "regardless of which parser found the citation"
    )


def test_an_inactive_citeurl_reports_a_reason():
    """A silent optional integration is worse than an absent one.

    CI found CiteURL installed and the bridge reporting False, with the cause
    discarded by a bare except. The reason is now recorded, so the next
    failure of this kind is diagnosable from the status line alone.
    """
    s = integrations.status()
    if not s["citeurl"]:
        assert s.get("citeurl_error"), "an inactive bridge must say why"
        assert ":" in s["citeurl_error"]
    else:
        assert "citeurl_error" not in s

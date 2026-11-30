"""Reporter table, text utilities and CLI tests."""

from __future__ import annotations

import os

import pytest

from lawcitebuster import reporters
from lawcitebuster.cli import main
from lawcitebuster.textutil import (
    best_window_ratio,
    case_names_match,
    normalize_case_name,
    normalize_for_quote_search,
    quote_fragments,
)

BRIEF = os.path.join(os.path.dirname(__file__), "..", "examples", "demo_brief.md")
CONTRACT = os.path.join(os.path.dirname(__file__), "..", "examples", "demo_contract.md")
LIBRARY = os.path.join(os.path.dirname(__file__), "..", "examples", "library")


# --- reporters ----------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("U.S.", "U.S."),
        ("US", "U.S."),
        ("F.3d", "F.3d"),
        ("F. Supp. 2d", "F. Supp. 2d"),
        ("F.Supp.2d", "F. Supp. 2d"),
        ("So. 2d", "So. 2d"),
        ("N.Y.S.2d", "N.Y.S.2d"),
        ("Cal. Rptr. 3d", "Cal. Rptr. 3d"),
        ("F. App'x", "F. App'x"),
    ],
)
def test_reporter_lookup_variants(raw, expected):
    rep = reporters.lookup(raw)
    assert rep is not None, raw
    assert rep.cite == expected


def test_unknown_reporter_is_not_found():
    assert reporters.lookup("Zz. Rptr.") is None


@pytest.mark.parametrize(
    "cite,year,ok",
    [
        ("F.2d", 1980, True),
        ("F.2d", 2019, False),
        ("F.3d", 2000, True),
        ("F.3d", 1950, False),
        ("F.4th", 2023, True),
        ("F. Supp. 2d", 2005, True),
        ("F. Supp. 2d", 2020, False),
        ("U.S.", 1954, True),
    ],
)
def test_series_year_coverage(cite, year, ok):
    assert reporters.lookup(cite).covers_year(year) is ok


def test_series_boundaries_have_grace():
    """Volumes straddle years, so a boundary year must not be rejected."""
    assert reporters.lookup("F.2d").covers_year(1993) is True
    assert reporters.lookup("F.3d").covers_year(1993) is True


def test_series_for_year_suggests_the_right_series():
    assert reporters.series_for_year("F.", 2019).cite == "F.3d"
    assert reporters.series_for_year("F.", 1980).cite == "F.2d"


def test_volume_plausibility_is_generous():
    us = reporters.lookup("U.S.")
    assert us.volume_plausible(600) is True
    assert us.volume_plausible(1200) is False
    assert us.volume_plausible(0) is False


def test_reporters_db_bridge_returns_none_when_absent():
    """Without reporters-db the bridge must abstain, not deny."""
    result = reporters.reporters_db_knows("U.S.")
    assert result is None or result is True


# --- text utilities -----------------------------------------------------


def test_case_name_normalization_drops_corporate_noise():
    assert normalize_case_name("Bell Atlantic Corp. v. Twombly") == normalize_case_name(
        "Bell Atlantic Corporation v. Twombly"
    )


@pytest.mark.parametrize(
    "a,b",
    [
        ("Roe v. Wade", "Roe v. Wade"),
        ("Brown v. Board of Education", "Brown v. Board of Education of Topeka"),
        ("Anderson v. Liberty Lobby, Inc.", "Anderson v. Liberty Lobby"),
        ("United States v. Nixon", "U.S. v. Nixon"),
        ("Ashcroft v. Iqbal", "Ashcroft v. Iqbal, et al."),
    ],
)
def test_matching_case_names(a, b):
    matched, score = case_names_match(a, b)
    assert matched, (a, b, score)


@pytest.mark.parametrize(
    "a,b",
    [
        ("Roe v. Wade", "Doe v. Bolton"),
        ("Miranda v. Arizona", "Brown v. Board of Education of Topeka"),
        ("Celotex Corp. v. Catrett", "Anderson v. Liberty Lobby, Inc."),
    ],
)
def test_non_matching_case_names(a, b):
    matched, score = case_names_match(a, b)
    assert not matched, (a, b, score)


def test_missing_name_does_not_contradict():
    assert case_names_match(None, "Roe v. Wade")[0] is True


def test_quote_normalization_removes_brackets_and_footnote_marks():
    assert "sic" not in normalize_for_quote_search("the rule [sic] applies")
    normalized = normalize_for_quote_search("the rule applies.12")
    assert "12" not in normalized


def test_quote_fragments_split_on_ellipsis():
    frags = quote_fragments(
        "the first part of the sentence ... the second part of the sentence"
    )
    assert len(frags) == 2


def test_quote_fragments_handle_unicode_ellipsis():
    frags = quote_fragments("first part of this text … second part of this text")
    assert len(frags) == 2


def test_best_window_ratio_distinguishes_near_from_absent():
    haystack = normalize_for_quote_search(
        "the mere existence of some alleged factual dispute between the parties "
        "will not defeat an otherwise properly supported motion"
    )
    near = normalize_for_quote_search(
        "the mere existence of some alleged factual dispute between the party "
        "will not defeat an otherwise properly supported motion"
    )
    absent = normalize_for_quote_search(
        "summary judgment is a disfavored procedural shortcut that must be denied"
    )
    assert best_window_ratio(near, haystack) > 0.9
    assert best_window_ratio(absent, haystack) < 0.7


# --- CLI ----------------------------------------------------------------


def test_cli_exit_code_two_on_failures(capsys):
    code = main([BRIEF, "--corpus", LIBRARY, "--no-color"])
    out = capsys.readouterr().out
    assert code == 2
    assert "BUSTED" in out


def test_cli_exit_code_zero_on_a_clean_document(tmp_path, capsys):
    path = tmp_path / "clean.md"
    path.write_text("Roe v. Wade, 410 U.S. 113 (1973).\n")
    code = main([str(path), "--no-color", "--group", "format"])
    assert code == 0
    assert "CLEAN" in capsys.readouterr().out


def test_cli_strict_flags_unverified(tmp_path, capsys):
    path = tmp_path / "doc.md"
    path.write_text("Roe v. Wade, 410 U.S. 113 (1973).\n")
    assert main([str(path), "--no-color", "--strict"]) == 1
    assert "UNVERIFIED" in capsys.readouterr().out


def test_cli_warns_that_nothing_was_verified_without_a_library(tmp_path, capsys):
    path = tmp_path / "doc.md"
    path.write_text("Roe v. Wade, 410 U.S. 113 (1973).\n")
    main([str(path), "--no-color"])
    captured = capsys.readouterr()
    assert "no law library" in (captured.out + captured.err).lower()


def test_cli_json_output_parses(tmp_path, capsys):
    import json

    path = tmp_path / "doc.md"
    path.write_text("Smith v. Jones, 601 F.2d 1122 (9th Cir. 2019).\n")
    main([str(path), "--no-color", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "BUSTED"
    assert any(f["check"] == "series_year_consistent" for f in payload["findings"])


def test_cli_markdown_output(capsys):
    main([CONTRACT, "--no-color", "--format", "markdown"])
    out = capsys.readouterr().out
    assert out.startswith("# Law-Cite-Buster report")
    assert "Failures" in out


def test_cli_list_checks(capsys):
    assert main(["--list-checks"]) == 0
    out = capsys.readouterr().out
    assert "authority_exists" in out
    assert "reporter_known" in out


def test_cli_rejects_an_unknown_check(capsys):
    assert main([CONTRACT, "--only", "nonsense"]) == 3
    assert "unknown check" in capsys.readouterr().err


def test_cli_reports_a_missing_file(capsys):
    assert main(["/no/such/file.md"]) == 3
    assert "No such file" in capsys.readouterr().err


def test_cli_with_no_arguments(capsys):
    assert main([]) == 3


def test_cli_group_selection_limits_the_run(tmp_path, capsys):
    path = tmp_path / "doc.md"
    path.write_text("Roe v. Wade, 410 U.S. 113 (1973).\n")
    main([str(path), "--no-color", "--group", "format", "--format", "json"])
    import json

    payload = json.loads(capsys.readouterr().out)
    assert "authority_exists" not in payload["checks_run"]
    assert "reporter_known" in payload["checks_run"]


def test_cli_handles_several_documents(capsys):
    code = main([BRIEF, CONTRACT, "--corpus", LIBRARY, "--no-color", "--quiet"])
    out = capsys.readouterr().out
    assert code == 2
    assert "demo_brief.md" in out and "demo_contract.md" in out


def test_cache_file_is_written(tmp_path, capsys):
    cache = tmp_path / "cache.json"
    main([BRIEF, "--corpus", LIBRARY, "--cache", str(cache), "--no-color", "--quiet"])
    assert cache.exists()
    import json

    assert json.loads(cache.read_text())["entries"]


# --- vendored Free Law Project data --------------------------------------


def test_full_reporter_dataset_is_loaded():
    assert reporters.HAS_FULL_DATA, "lawcitebuster/data/reporters.json should ship"
    assert len(reporters.all_reporters()) > 1000


def test_long_tail_reporters_resolve():
    """The whole point of vendoring: state and specialty coverage."""
    for cite in ("Ohio St. 3d", "Vt.", "Haw.", "Okla. Crim.", "N.Y.S.3d", "B.R."):
        assert reporters.lookup(cite) is not None, cite


def test_bankruptcy_reporter_is_not_a_baltimore_reporter():
    """Regression: reporters-db lists B.R. as a variant of Balt. C. Rep.

    Applying that variant unfiltered resolved every Bankruptcy Reporter
    citation to a 19th-century reporter and then failed it on the year check.
    A real edition must always beat a variant spelling of a different one.
    """
    rep = reporters.lookup("B.R.")
    assert rep is not None
    assert rep.cite == "B.R."
    assert rep.covers_year(1995) is True


def test_variations_never_shadow_a_real_edition():
    editions = {
        r.cite.replace(".", "").replace(" ", "").replace("'", "").lower()
        for r in reporters.all_reporters()
    }
    assert not (set(reporters.BY_VARIATION) & editions)


def test_hand_verified_spans_override_the_vendored_ones():
    """F. Supp. ran to 1998; the vendored data closes it in 1988."""
    rep = reporters.lookup("F. Supp.")
    assert rep.last_year == 1998
    assert rep.covers_year(1995) is True
    assert reporters.lookup("F. Supp. 2d").first_year == 1998


def test_early_supreme_court_citations_are_accepted():
    """Marbury is cited as 5 U.S. (1 Cranch) 137 (1803) as a matter of course.

    reporters-db dates the U.S. edition from 1875, when the reports took that
    name, so without an override the most famous citation in American law
    fails the year check.
    """
    assert reporters.lookup("U.S.").covers_year(1803) is True


def test_volume_ceilings_survive_the_import():
    us = reporters.lookup("U.S.")
    assert us.last_volume
    assert us.volume_plausible(1200) is False


def test_long_tail_reporters_skip_the_volume_check():
    """No invented ceilings: a reporter with no known limit is not measured."""
    rep = reporters.lookup("Okla. Crim.")
    assert rep.last_volume is None
    assert rep.volume_plausible(9999) is True


def test_vendored_data_carries_its_licence_notice():
    import json
    import os

    path = os.path.join(os.path.dirname(reporters.__file__), "data", "reporters.json")
    with open(path, encoding="utf-8") as fh:
        payload = json.load(fh)
    assert "BSD" in payload["_license"]
    assert "Free Law Project" in payload["_license"]

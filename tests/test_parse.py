"""Parser tests."""

from __future__ import annotations

import pytest

from lawcitebuster.parse import parse_document


def cites(text: str):
    return parse_document(text, use_eyecite=False).cases


def test_basic_full_citation():
    (c,) = cites("See Roe v. Wade, 410 U.S. 113, 153 (1973).")
    assert (c.volume, c.reporter, c.page) == (410, "U.S.", 113)
    assert c.pincite == (153, 153)
    assert c.year == 1973
    assert c.case_name == "Roe v. Wade"


def test_reporter_spacing_and_dots_are_tolerated():
    for raw in ("892 F.Supp.2d 445", "892 F. Supp. 2d 445", "892 F.  Supp.  2d  445"):
        (c,) = cites(f"Doe v. Roe, {raw} (D. Mass. 2012).")
        assert c.reporter == "F. Supp. 2d", raw


def test_case_name_does_not_swallow_the_sentence():
    (c,) = cites(
        "Defendant's contrary reading was rejected in Smith v. Jones, "
        "601 F.3d 1122 (9th Cir. 2010)."
    )
    assert c.case_name == "Smith v. Jones"


def test_case_name_keeps_corporate_suffix():
    (c,) = cites("Anderson v. Liberty Lobby, Inc., 477 U.S. 242 (1986).")
    assert c.case_name == "Anderson v. Liberty Lobby, Inc."


def test_case_name_keeps_internal_particles():
    (c,) = cites("Brown v. Board of Education, 347 U.S. 483 (1954).")
    assert c.case_name == "Brown v. Board of Education"


def test_case_name_strips_signal_words():
    (c,) = cites("Compare Alpha v. Beta, 600 U.S. 1 (2023).")
    assert c.case_name == "Alpha v. Beta"


def test_case_name_survives_a_line_break():
    (c,) = cites("as held in Ashcroft v. Iqbal, 556 U.S.\n662, 678 (2009).")
    assert c.case_name == "Ashcroft v. Iqbal"
    assert c.pincite == (678, 678)


def test_case_name_not_taken_across_a_paragraph_break():
    (c,) = cites("Smith v. Jones,\n\n410 U.S. 113 (1973).")
    assert c.case_name is None


def test_court_and_year_split_from_parenthetical():
    (c,) = cites("Doe v. Roe, 601 F.3d 1122 (9th Cir. 2010).")
    assert c.court == "9th Cir."
    assert c.year == 2010


def test_pincite_range_shorthand_is_expanded():
    (c,) = cites("Roe v. Wade, 410 U.S. 113, 152-56 (1973).")
    assert c.pincite == (152, 156)


def test_unknown_reporter_is_still_extracted():
    (c,) = cites("Fake v. Case, 12 Zz. Rptr. 99 (2020).")
    assert c.volume == 12
    assert "Zz" in c.reporter


def test_prose_numbers_are_not_citations():
    text = "In 2020 the 15 plaintiffs filed 3 motions and 2 replies."
    assert cites(text) == []


def test_in_re_citation():
    (c,) = cites("In re Grand Jury Subpoena, 912 F.3d 623 (D.C. Cir. 2019).")
    assert c.case_name is not None
    assert c.case_name.startswith("In re")


# --- statutes ------------------------------------------------------------


def test_statute_citation():
    doc = parse_document("Brought under 42 U.S.C. § 1983.", use_eyecite=False)
    (s,) = doc.statutes
    assert (s.code, s.title, s.section) == ("U.S.C.", "42", "1983")


def test_statute_label_does_not_absorb_the_full_stop():
    doc = parse_document("Relief under 42 U.S.C. § 1983.", use_eyecite=False)
    assert doc.statutes[0].label == "42 U.S.C. § 1983"


def test_cfr_citation():
    doc = parse_document("See 17 C.F.R. § 240.10b-5 (2024).", use_eyecite=False)
    (s,) = doc.statutes
    assert s.code == "C.F.R."
    assert s.title == "17"
    assert s.section == "240.10b-5"


# --- quotations ----------------------------------------------------------


def test_quote_is_attributed_to_the_following_citation():
    doc = parse_document(
        'The Court was clear: "the mere existence of some alleged factual '
        'dispute will not defeat the motion." Anderson v. Liberty Lobby, '
        "Inc., 477 U.S. 242, 247 (1986).",
        use_eyecite=False,
    )
    (q,) = doc.quotes
    assert q.attributed_to is not None
    assert q.attributed_to.base == "477 U.S. 242"


def test_quote_in_a_parenthetical_attaches_to_the_citation_before_it():
    doc = parse_document(
        'See Smith v. Jones, 601 F.3d 1122, 1130 (9th Cir. 2010) '
        '("conclusory denials cannot defeat a well-pleaded complaint").',
        use_eyecite=False,
    )
    (q,) = doc.quotes
    assert q.attributed_to is not None
    assert q.attributed_to.base == "601 F.3d 1122"


def test_a_short_quote_does_not_shift_later_quote_pairing():
    """Regression: a minimum length inside the quote regex broke pairing.

    With the minimum in the pattern, the scanner skipped the opening
    delimiter of "Term" and then read its closing delimiter as an opening
    one, mis-pairing every quotation after it.
    """
    doc = parse_document(
        '1.1 "Term" means two years.\n'
        '2.1 Liability is excused by a "Force Majeure Event" only.\n'
        '3.1 The parties agree that "this longer passage is quoted exactly".\n',
        use_eyecite=False,
    )
    phrases = {t.term for t in doc.quoted_candidates}
    assert "Force Majeure Event" in phrases
    bodies = [q.text for q in doc.quotes if not q.block]
    assert any("this longer passage is quoted exactly" in b for b in bodies)


def test_curly_apostrophes_do_not_create_quotations():
    doc = parse_document(
        "The party’s obligations and the plaintiff’s claims differ.",
        use_eyecite=False,
    )
    assert doc.quotes == []


def test_block_quotes_are_found():
    doc = parse_document(
        "The court explained:\n\n> the statute means what it says here\n\n"
        "Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010).",
        use_eyecite=False,
    )
    assert any(q.block for q in doc.quotes)


# --- definitions and references -----------------------------------------


def test_defined_terms_are_found():
    doc = parse_document(
        '"Confidential Information" means non-public information.\n'
        'The parties agree (the "Agreement") to the following.',
        use_eyecite=False,
    )
    terms = {t.term for t in doc.defined_terms}
    assert "Confidential Information" in terms
    assert "Agreement" in terms


def test_statute_sections_are_not_internal_cross_references():
    """Regression: "42 U.S.C. § 1983" must not read as a reference to § 1983."""
    doc = parse_document("Brought under 42 U.S.C. § 1983.", use_eyecite=False)
    assert doc.cross_refs == []


def test_internal_section_reference_is_found():
    doc = parse_document(
        "Section 1. Scope\n\n1.1 Terms apply.\n\n"
        "Section 2. Duties\n\n2.1 See Section 1.1 for scope.",
        use_eyecite=False,
    )
    targets = {(r.kind, r.target) for r in doc.cross_refs}
    assert ("section", "1.1") in targets


def test_a_heading_is_not_a_reference_to_itself():
    doc = parse_document("Section 4.2 Payment\n\nThe buyer pays.", use_eyecite=False)
    assert doc.cross_refs == []
    assert "4.2" in doc.anchor_labels("section")


def test_document_date_is_read():
    doc = parse_document("Dated: March 14, 2026\n\nText.", use_eyecite=False)
    assert doc.date is not None
    assert (doc.date.year, doc.date.month, doc.date.day) == (2026, 3, 14)


def test_stats_are_populated():
    doc = parse_document("Roe v. Wade, 410 U.S. 113 (1973).", use_eyecite=False)
    assert doc.stats["case_citations"] == 1
    assert doc.stats["characters"] > 0


def test_nested_parenthetical_still_yields_a_year():
    (c,) = cites("Smith v. Jones, 601 F.3d 1122 (C.A.9 (Cal.) 2010).")
    assert c.year == 2010


def test_trailing_parenthetical_after_the_court():
    (c,) = cites("Smith v. Jones, 601 F.3d 1122 (9th Cir. 2010) (en banc).")
    assert c.year == 2010
    assert c.court == "9th Cir."

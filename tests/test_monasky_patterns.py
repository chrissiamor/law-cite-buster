"""Regressions from a real Supreme Court brief (Monasky v. Taglieri, brief of
respondent): correct quotations and citations that were reported as
misquotes, fabrications or unverified."""

import json

from lawcitebuster import web

ABBOTT = ("The Convention was adopted in 1980 in response to the problem of "
          "international child abductions during domestic disputes. It is based "
          "on the principle that the best interests of the child are well served "
          "when decisions regarding custody rights are made in the country of "
          "habitual residence.")
LOZANO = ("The return remedy in effect lays venue for the ultimate custody "
          "determination in the child's country of habitual residence.")
SAKS = ("Judges must strive always to avoid a common tendency to prefer their "
        "own country's approach.")
REDMOND = ("The entirety of the child's situation matters. The temptation is to "
           "focus on one factor alone.")


def run(text, lookups):
    return json.loads(web.analyze_json(json.dumps(
        {"text": text, "name": "t", "lookups": lookups})))


def found(cite, name, text):
    return {"citation": cite, "status": "found", "case_name": name,
            "text": text, "text_is_complete": True}


def quotes(rep):
    return [(f["outcome"], f["subject"], f["message"]) for f in rep["findings"]
            if f["check"] == "quote_supported"]


def test_pdf_hyphenation_brackets_and_star_ellipses_are_not_misquotes():
    text = (
        'The Convention is "based on the principle that the best in- terests of '
        'the child are well served." Abbott v. Abbott, 560 U.S. 1, 20 (2010).\n\n'
        'Return "in effect, lay[s] venue for the ultimate custody deter- '
        'mination." Lozano v. Montoya Alvarez, 572 U.S. 1, 11 (2014).\n\n'
        'Courts look to "the entirety of the child\'s situation. * * * The '
        'temptation is to focus on one factor alone." Redmond v. Redmond, 724 '
        'F.3d 729, 744 (7th Cir. 2013).\n'
    )
    rep = run(text, [found("560 U.S. 1", "Abbott v. Abbott", ABBOTT),
                     found("572 U.S. 1", "Lozano v. Montoya Alvarez", LOZANO),
                     found("724 F.3d 729", "Redmond v. Redmond", REDMOND)])
    got = quotes(rep)
    assert got and all(o == "pass" for o, _, _ in got), got


def test_quote_found_in_another_cited_case_is_a_warning_not_a_fabrication():
    text = (
        'See Air France v. Saks, 470 U.S. 392, 404 (1985). Indeed, "Judges must '
        'strive always to avoid a common tendency to prefer their own country\'s '
        'approach." Lozano v. Montoya Alvarez, 572 U.S. 1, 11 (2014).\n'
    )
    rep = run(text, [found("470 U.S. 392", "Air France v. Saks", SAKS),
                     found("572 U.S. 1", "Lozano v. Montoya Alvarez", LOZANO)])
    (outcome, _, message), = quotes(rep)
    assert outcome == "warn"
    assert "Air France v. Saks" in message


def test_citations_outside_us_case_law_are_not_sent_or_accused():
    text = (
        "Office of the Children's Lawyer v. Balev, [2018] 1 S.C.R. 398, ¶ 43.\n"
        "LK v Director-General (2009) 237 CLR 582.\n"
        "Smith v. Jones, 2016 WL 10951, at *3 (D. Mass. 2016).\n"
        "Hague Convention, Oct. 25, 1980, 1343 U.N.T.S. 89.\n"
        "See 6 Oxford English Dictionary 996 (2d ed. 1989).\n"
        "People v. Smith (1990) 50 Cal.3d 100.\n"
    )
    got = json.loads(web.extract_citations_json(json.dumps({"text": text})))
    assert got["citations"] == ["50 Cal. 3d 100"]

    # Even if a lookup said "not found" for them, nothing outside US case
    # law may fail as nonexistent or as an unknown reporter.
    rep = run(text, [{"citation": c, "status": "not_found"} for c in
                     ["1 S.C.R. 398", "237 CLR 582", "2016 WL 10951", "1343 U.N.T.S. 89"]])
    bad = [f for f in rep["findings"] if f["outcome"] == "fail"
           and f["check"] in ("authority_exists", "reporter_known", "case_name_matches")
           and "Cal" not in f["subject"]]
    assert not bad, bad
    outside = [f for f in rep["findings"] if f.get("coverage") == "outside"]
    assert len(outside) == 5
    assert rep["counts"]["outside"] == 5
    assert all(f["outcome"] == "skip" for f in outside)


def test_quote_from_a_foreign_case_is_not_covered():
    text = ('Habitual residence "is a question of fact which should not be '
            'glossed." Punter v Secretary for Justice, [2007] 1 NZLR 40.\n')
    rep = run(text, [])
    (outcome, _, message), = quotes(rep)
    assert outcome == "skip" and "outside the libraries" in message
    assert rep["counts"]["skip"] == 0

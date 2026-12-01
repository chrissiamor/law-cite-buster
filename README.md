# Law-Cite-Buster

Plausibility and Fact-Checking for Legal Documents
Law-Cite-Buster is designed to address a fundamental issue in legal drafting: a document can look accurate on the surface while containing information that is factually or legally incorrect.

A legal citation may be formatted correctly, name a real court and read perfectly well, and still be wrong: the reporter series may not have been publishing in the year given, the pincite may fall outside the opinion, the quoted words may not appear in it, the short form may have no antecedent, or the case may not exist at all.

Law-Cite-Buster focuses on identifying these inconsistencies through a series of objective, deterministic checks. Rather than relying solely on how convincing a citation or document appears, it examines whether the underlying information can be independently verified.

These checks include confirming that the reporter exists, the publication year is consistent with the reporter series, the authority is available in a recognized law library, the case name matches the cited reference, quoted language actually appears in the opinion, and internal cross-references within the document lead to the correct locations.

The goal is straightforward: make legal documents more reliable by verifying that their citations, authorities, quotations, and internal references hold up to scrutiny.

## What it does not do

Law-Cite-Buster cannot tell you whether an authority *supports* the proposition it
is cited for, whether an argument is sound, or whether the law was applied
correctly. Those are not mechanical properties and this is not a tool that
can check them. It also does not replace a citator.

The analogy to PoseBusters holds precisely because it is narrow. PoseBusters
does not tell you a pose is the right pose; it tells you the pose is not
impossible. That turned out to be worth a great deal, because the failures it
catches are the ones that are embarrassing in public.

## Reporter data

The offline checks need one piece of real-world data: which reporters exist
and when each series was publishing. That table is vendored from Free Law
Project's [reporters-db](https://github.com/freelawproject/reporters-db) into
`lawcitebuster/data/reporters.json`, 1,338 series with year spans, rather than
taken as a dependency, so the format checks work with no package access and
inside a browser.

Refresh it with:

```bash
git clone --depth 1 https://github.com/freelawproject/reporters-db
python tools/import_reporters.py reporters-db lawcitebuster/data/reporters.json
```

Two layers sit on top of the vendored data, both deliberate:

- **Hand-verified spans win for high-traffic reporters.** A few boundaries in
  the vendored set are earlier than the real ones. It closes `F. Supp.` in
  1988, where the series ran to 1998, and on a reporter that briefs cite
  constantly, a span closing too early means false accusations against good
  citations. The ~54 series in `_TABLE` override the import.
- **`U.S.` is dated from 1790, not 1875.** reporters-db dates the edition from
  when the reports took that name, but *Marbury* is cited as `5 U.S. (1
  Cranch) 137 (1803)` as a matter of course.

Variant spellings from the import are filtered hard: a variant is dropped when
its squashed form is itself a real edition. Unfiltered, reporters-db's listing
of `B.R.` as a variant of `Balt. C. Rep.` resolves every Bankruptcy Reporter
citation to a 19th-century reporter and then fails it on the year check.

Reporter data is used under the BSD 2-Clause License; the notice is in
`LICENSES/reporters-db.txt` and inside the generated JSON. If `reporters-db`
is pip-installed it is consulted as the source of truth instead; if the
generated file is missing, the package falls back to its built-in table.

## Install

```bash
pip install -e .                 # no dependencies at all
pip install -e ".[citations]"    # courts-db + CiteURL, both tested
pip install -e ".[all]"          # the above plus eyecite, rapidfuzz, pypdf
```

Python 3.10+. The format checks, internal-consistency checks, `.docx`
extraction and the local law library all work with no third-party packages,
which is what lets the whole thing run in a browser.

## In Microsoft Word

The website asks a lawyer to export a PDF mid-draft, which they will not do.
`site/addin/` is an Office add-in that puts the same checker in a pane beside
the document:

- reads the draft in place, so nothing is exported or uploaded
- every finding has **Show in document**, which selects the offending text
- the checker runs in the pane's webview, so the draft never leaves the machine

```bash
python site/addin/configure.py <your-github-username>
```

Then enable GitHub Pages and sideload `site/addin/manifest.xml`. Full steps,
and an honest list of what has never been run, in
[`site/addin/README.md`](site/addin/README.md).

## Optional integrations

Three bridges to the legal Python ecosystem. All optional, all degrading to
*not checked* rather than to a wrong answer when absent.

| Extra | Library | What it adds | Tested here |
|---|---|---|---|
| *(vendored)* | [courts-db](https://github.com/freelawproject/courts-db) | The `court_known` check: 1,961 court abbreviations and each court's type, bundled in `lawcitebuster/data/courts.json` | no, it ships with the package |
| `[links]` | [CiteURL](https://github.com/raindrum/citeurl) | A free public URL on every finding | yes |
| `[eyecite]` | [eyecite](https://github.com/freelawproject/eyecite) | Better citation extraction | **no, see below** |

**courts-db** does something the regexes can't. Its records carry each court's
type, so "a district court in a circuit reporter" is decided on real data:

```
X FAIL [court_known] major line 3
    '2d Cir.' is Court of Appeals for the Second Circuit, an appellate court,
    but F. Supp. 3d publishes trial decisions.
```

A court it *cannot* resolve is a warning, not a failure. The database has
gaps (`N.Y.` as a court is absent), so a miss is as likely to be a data gap as
an error. Note that courts-db's own `find_court` matches full court *names* and
rejects every real abbreviation; the bridge indexes `citation_string` instead.

**CiteURL** puts a link on each finding, resolving to CourtListener for cases
and Cornell LII for statutes, so a flagged citation can be read without a
subscription.

**eyecite is the honest exception.** It needs `regex`, `pyahocorasick` and
`fast-diff-match-patch`, three C extensions that would not build in the
environment this package was written in. The bridge in `parse.py` is written
against the documented API and **has never been run.** It is strictly
optional, and a test asserts parsing is identical with and without it, so it
can never be load-bearing. CI installs it; treat that as the first real
exercise it gets.

The built-in reporter table is used either way; see below.

## Use

```bash
# internal consistency only; needs nothing
lawcitebuster contract.docx --group internal

# verify citations against a local law library
lawcitebuster brief.docx --corpus ./library

# verify against CourtListener, caching lookups
lawcitebuster brief.docx --courtlistener --cache .lawcitebuster-cache.json

# machine-readable, for CI or a document pipeline
lawcitebuster brief.docx --corpus ./library --format json
```

```python
import lawcitebuster

report = lawcitebuster.bust_file("brief.docx", corpus="./library")
print(report.verdict())                    # CLEAN / QUESTIONABLE / UNVERIFIED / BUSTED
for f in report.failures:
    print(f.location.line, f.check, f.message)
```

Exit codes: `0` clean, `1` warnings (or unverified under `--strict`), `2` a
check failed, `3` the run could not be completed.

## The output

```
demo_brief.md: BUSTED
  113 passed, 16 failed, 3 warnings, 2 unverified
  parsed: 12 case cites, 3 statute cites, 6 quotations
  library: corpus (14 lookups)

                                                rk vp sy cr ps yf cc AE NM ym pr NT qa QS
Ashcroft v. Iqbal, 556 U.S. 662                 +  +  +  .  +  +  +  +  +  +  +  +  .  .
Smith v. Jones, 601 F.2d 1122                   +  +  X  +  +  +  +  X  .  .  .  .  .  .
Miranda v. Arizona, 347 U.S. 483                +  +  +  .  +  +  X  +  X  +  +  +  .  .
Roe v. Wade, 410 U.S. 113                       +  +  +  .  .  +  +  +  +  +  .  X  .  .
"summary judgment is a disfavored shortcut..."  .  .  .  .  .  .  .  .  .  .  .  .  +  X
```

One row per citation or quotation, one column per check, as in PoseBusters.
`+` passed, `X` failed, `!` warning, `?` **not verified**, `.` not applicable.

## Four outcomes, not two

This is the one design decision worth explaining, because getting it wrong
would make the tool actively dangerous.

PoseBusters checks pass or fail: a bond length is always measurable. A
citation is only checkable if a law library can be reached. So Law-Cite-Buster has a
fourth outcome, and **`?` never counts as a pass**:

| | meaning |
|---|---|
| `+` | checked, and fine |
| `X` | checked, and wrong |
| `!` | checked, and questionable: a near-verbatim quote, a year off by one |
| `?` | **not checked**: no library, no full text, backend unreachable |

Consequences that follow from this and that the test suite enforces:

- With no library configured, existence and quotation checks report `?` for
  every citation. The document is never called clean on that basis.
- A citation missing from a *partial* corpus reports `?`, not `X`. A library
  only gets to call a citation nonexistent if it declares itself
  comprehensive for that kind of authority.
- A quotation that cannot be found in an *excerpt* reports `?`, not `X`.
  Absence from a fragment is not absence from the opinion.
- Subsequent treatment reports `?` unless the backend actually tracks
  overruling. CourtListener does not, so Law-Cite-Buster says so rather than
  implying a case is still good law. Run a citator.

`--strict` turns unverified into a nonzero exit, which is the right setting
for a document about to be filed.

## Checks

Format and internal checks need nothing. The rest need a library.

| group | check | catches |
|---|---|---|
| format | `reporter_known` | invented reporter abbreviations |
| format | `volume_plausible` | volume numbers beyond what exists |
| format | `series_year_consistent` | `601 F.2d 1122 (2019)`, and F.2d ended in 1993 |
| format | `court_reporter_consistent` | a district court in a circuit reporter |
| format | `pincite_sane` | pincites before the opinion's first page |
| format | `year_not_future` | decisions dated after the document |
| format | `citation_consistency` | one citation given two different case names |
| format | `short_form_antecedent` | `id.` with nothing before it |
| authority | `authority_exists` | citations to nothing |
| authority | `case_name_matches` | a real citation with the wrong case on it |
| authority | `year_matches`, `court_matches` | wrong parentheticals |
| authority | `pincite_in_range` | pincites past the end of the opinion |
| quotes | `quote_attributed` | long quotations with no citation |
| quotes | `quote_supported` | **words that are not in the opinion** |
| internal | `cross_refs_resolve` | references to sections that do not exist |
| internal | `definitions_unique` | a term defined twice, differently |
| internal | `defined_terms_used` | definitions nothing uses |
| internal | `quoted_terms_defined` | terms of art never defined (`--all`) |
| quotes | `quote_is_current_text` | **a provision quoted as it read before an amendment** |
| temporal | `provision_repealed` | citing a repealed or reclassified provision |
| temporal | `provision_amended_since` | law that changed after the document's date |
| temporal | `authority_version` | which date's text was actually checked |
| temporal | `authority_predates_document` | citing the future |

`lawcitebuster --list-checks` prints the current set.

The highest-value checks are `case_name_matches` and `quote_supported`,
because they catch the failures that *survive* a naive verification pass. A
fabricated citation that happens to resolve to a real reporter page looks
verified until you compare the case name. A fabricated quotation attached to a
genuine, correctly-cited case looks verified until you read the opinion.

## Law that has gone out of date

Three separate failures hide under "the law changed", and they need different
checks:

**The authority was overruled.** Not checked. No free source reports whether a
case is still good law, so there is no check for it rather than one that would
report unverified on every case. Use a citator: Shepard's, KeyCite or BCite.
A curated list of 38 overrulings remains in `lawcitebuster/data/treatment.json`
for anyone who wants to restore a check that flags the well-known ones.

**The provision is no longer the operative citation.** `provision_repealed`
catches repeal and editorial reclassification, such as the Voting Rights Act
provisions that moved from Title 42 to Title 52 in 2014 while the old
citations stayed in circulation.

**The provision was amended, and the document predates the amendment.**
`provision_amended_since` compares the amendment dates against the document's
own date (or `--as-of`) and fails when the law moved afterwards. The document
can be internally perfect and still describe law that no longer exists.

The sharpest of the four is `quote_is_current_text`, because nothing else
notices it. Consider:

> Parties may obtain discovery of any relevant matter, and "[r]elevant
> information need not be admissible at the trial if the discovery appears
> reasonably calculated to lead to the discovery of admissible evidence."
> Fed. R. Civ. P. 26(b)(1).

Every other check passes. The rule exists, the citation is correctly formed,
the subsection is right, and the quotation is word-perfect, against the text
deleted by the 2015 amendment, which replaced it with a proportionality
standard. A checker that verified the citation and then the quotation against
the current text would report "words not found", which is true and
useless. Law-Cite-Buster says which version it matched and when that version died:

```
X FAIL [quote_is_current_text] critical line 52
    This quotes Fed. R. Civ. P. 26(b)(1) as it read before 2015-12-01, not as
    it reads now. That version was in force 1970-07-01 to 2015-12-01 (text
    before the 2015 amendment).
```

For this to work the backend must supply amendment history. A corpus record
carries it as a `versions` list, oldest first:

```json
{"code": "Fed. R. Civ. P.", "section": "26(b)(1)",
 "tracks_versions": true,
 "versions": [
   {"effective_from": "1970-07-01", "effective_to": "2015-12-01",
    "note": "text before the 2015 amendment", "text": "..."},
   {"effective_from": "2015-12-01", "effective_to": null,
    "note": "as amended effective December 1, 2015", "text": "..."}]}
```

`effective_to: null` marks the text in force. `tracks_versions` is the same
idea as the `comprehensive` flag: without it, an empty history means "this
backend has no version data" (`?`) rather than "this provision has never been
amended" (`+`).

With `--ecfr`, the history is fetched rather than declared: the eCFR serves
dated snapshots, so Law-Cite-Buster pulls the text in force on the document's date
alongside the current text and compares them. No `--as-of` needed, because the
document's own date is used when it has one.

## Law libraries

Backends are tried in order until one gives a real answer.

**`--corpus PATH`**: JSON or JSONL on disk, a single file or a directory.
Point it at a matter's authorities, a bulk export, or a firm collection. Works
offline.

```json
{"cite": "410 U.S. 113",
 "parallel_cites": ["93 S. Ct. 705"],
 "case_name": "Roe v. Wade",
 "court": "Supreme Court of the United States",
 "date_filed": "1973-01-22",
 "first_page": 113, "last_page": 178,
 "treatment": ["overruled by Dobbs v. Jackson Women's Health Org."],
 "tracks_treatment": true,
 "text_file": "opinions/roe.txt",
 "text_is_complete": true}
```

Add `_library.json` with `{"comprehensive": true}` **only** if the corpus
really is complete for its jurisdiction. That flag is what licenses Law-Cite-Buster
to report a citation as nonexistent rather than merely unverified. Leave it
off and misses degrade to `?`, which is the safe default.

`tracks_treatment: true` says the records carry subsequent-treatment data, so
an empty `treatment` list means "none recorded" rather than "not checked".

**`--courtlistener`**: Free Law Project's corpus of published US case law.
Comprehensive, so its misses are real evidence. Supply a token via
`--cl-token` or `$COURTLISTENER_TOKEN`; unauthenticated callers are rate
limited. Returns opinion text, which is what makes `quote_supported` work.

**`--ecfr`**: the eCFR's dated full-text endpoint, for `N C.F.R. § X`. With
`--as-of YYYY-MM-DD` it checks the text as it stood on that date.

**`--cache PATH`**: a JSON file of results. Makes reruns fast and the report
reproducible and auditable. Only conclusive results are cached: caching an
unreachable backend would turn one network blip into a permanently unverified
citation.

Writing another backend means implementing `lookup_case`, `lookup_statute`
and a `comprehensive` property, returning `LookupResult.hit`,
`LookupResult.missing` or `LookupResult.unavailable`. See
`lawcitebuster/providers/corpus.py`.

## Try it

Two example documents ship with planted errors, and a small demo library:

```bash
lawcitebuster examples/demo_brief.md --corpus examples/library
lawcitebuster examples/demo_contract.md --all
```

The brief contains a reporter series that had stopped publishing, a district
court in a circuit reporter, one citation carrying two different case names, a
case that has been overruled, a fabricated quotation, a pincite past the end
of the opinion, an impossible volume number, a decision dated in the future,
and a statute that does not exist. The contract contains a dangling section
reference, a missing exhibit, a term defined twice with conflicting text, an
unused definition, and an undefined term of art.

## Status

Alpha. The offline checks, the local corpus backend, `.docx` extraction and
the full check framework are exercised by 255 tests.

The browser path to the live services, through the Cloudflare Worker in
`site/proxy/`, has been run against them: CourtListener case lookups and
opinion text, and eCFR amendment histories and section text, all verified
end to end on 30 November 2026. The command-line backends, `--courtlistener`
and `--ecfr`, call the same services directly and have not been run against
them. Treat their HTTP details as the part most likely to need a fix, and
note that the three-valued return type means a broken backend degrades to
`?` rather than to a false clean report.

Coverage is US-centric: the reporter table and citation patterns assume US
conventions. The architecture does not: a UK or EU citation parser and
provider would drop in alongside.

```bash
python -m pytest tests/ -q
```

## License

MIT.

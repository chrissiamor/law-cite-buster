# Contributing

## Setup

```bash
pip install -e ".[all,dev]"
python -m pytest tests/ -q
```

Run the suite **both ways** before opening a PR, because the two
configurations test different things:

```bash
pip install -e . && python -m pytest tests/ -q          # 216 pass, 22 skip
pip install -e ".[all]" && python -m pytest tests/ -q   # 238 pass
```

A bare install must always work. The package carries no required
dependencies, and that is what lets it run in a browser through Pyodide, so
an optional library imported at module scope in the core is a bug, and CI
fails on it.

## The one rule that matters

**A check that could not run must never report a pass.**

Outcomes are four-valued, not two:

| | meaning |
|---|---|
| `PASS` | checked, and fine |
| `FAIL` | checked, and wrong |
| `WARN` | checked, and questionable |
| `SKIP` | **not checked**: no library, no text, backend unreachable |

Most of the subtle work in this codebase is keeping `SKIP` and `FAIL` apart.
Some worked examples, each of which has a test:

- A citation missing from a *partial* corpus is `SKIP`, not `FAIL`. Only a
  library that declares itself `comprehensive` may call a citation fake.
- A quotation absent from *truncated* opinion text is `SKIP`. Accusing
  someone of inventing a quote on the basis of text you didn't fetch is the
  worst thing this tool could do.
- A court that `courts-db` cannot resolve is `WARN`, not `FAIL`. The database
  has gaps, `N.Y.` as a court is missing, so a miss is as likely to be a
  data gap as an error.
- There is no `negative_treatment` check. It was removed because no free
  source tracks overruling, so it could only ever report unverified, plus the
  38 cases in `lawcitebuster/data/treatment.json`. If you restore it, that
  list may turn an unverified into a `FAIL` and must never turn one into a
  `PASS`.

## Adding a check

1. Write it in the right module under `lawcitebuster/checks/`, returning
   `Finding` objects. Set `needs_library=True` if it needs a corpus.
2. Add it to that module's `CHECKS` tuple.
3. Give it a two-letter abbreviation in `lawcitebuster/web.py` (`ABBREV`). CI
   fails if two checks share one, because the matrix becomes unreadable.
4. Test the failure case, the passing case, **and the unverifiable case**.

A check must never raise. The runner converts an exception into a `SKIP` so
one bad backend cannot silently drop the rest of a report, but relying on
that is not a substitute for handling your own errors.

## Refreshing the reporter data

```bash
git clone --depth 1 https://github.com/freelawproject/reporters-db
python tools/import_reporters.py reporters-db lawcitebuster/data/reporters.json
```

Two override layers in `lawcitebuster/reporters.py` are deliberate and should
survive a refresh, read the comments before removing either:

- hand-verified year spans win for high-traffic reporters (upstream closes
  `F. Supp.` in 1988; the series ran to 1998)
- `U.S.` is dated from 1790, not 1875, or *Marbury* fails the year check

Variant spellings are filtered where they collide with a real edition.
Upstream lists `B.R.` as a variant of `Balt. C. Rep.`; unfiltered, every
Bankruptcy Reporter citation resolves to a 19th-century reporter.

## Things to be careful about

**Don't widen the browser build's network reach casually.** The site's
promise is that the document never leaves the tab. `site/index.html` has a
Content Security Policy that enforces it; the citation proxy is off by
default and its endpoint must be added to `connect-src` deliberately.

**The citation proxy accepts citations, not content.** `site/proxy/worker.js`
gates every input on one regex so the endpoint structurally cannot carry a
document. Don't loosen it.

**Don't commit documents.** `.gitignore` excludes `*.docx` and `*.pdf`
outside `examples/`. Briefs people send you for checking are privileged.

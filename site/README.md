# Law-Cite-Buster, the public site

A static page that checks a brief's citations with **nothing stored and nothing sent to a server**. The
checker is the `lawcitebuster` Python package compiled to WebAssembly and run in
the visitor's own browser tab.

```
site/
  index.html          the page
  style.css           no framework, no build step
  app.js              extraction + rendering; the only unverified layer
  config.js           deployment settings, the one file you edit
  vendor/
    lawcitebuster-0.3.0-py3-none-any.whl
  proxy/              OPTIONAL citation-lookup worker, off by default
    worker.js
    README.md
```

There is no build step, no bundler and no package.json.

## Do you need a GitHub account?

**No.** The site is static files, so the fastest route involves no git at all:

| Route | GitHub needed | Notes |
|---|---|---|
| Netlify Drop | no | Drag the `site/` folder onto app.netlify.com/drop. Live in seconds, HTTPS included. |
| Cloudflare Pages (direct upload) | no | "Upload assets" instead of connecting a repo. Free, fast CDN. |
| GitHub Pages | yes | Only worth it if you want version history and deploy-on-push. |
| Your own host | no | Any static web server. Must be HTTPS, see below. |

If you do want it in a repo with deploy-on-push, that is easy to set up, but
it is a convenience for you rather than a requirement for the site.

## Test it locally first

The page needs to be *served*, not opened as a `file://` URL, because
`micropip` fetches the wheel over HTTP:

```bash
cd site
python3 -m http.server 8000
# then open http://localhost:8000
```

First load pulls roughly 10 MB of WebAssembly runtime from jsDelivr and takes
a few seconds; after that the browser caches it. Try the sample brief link on
the page before using a real document.

## Serve it over HTTPS

Not because the document travels, it does not, but because the *code* does.
A page delivered over plain HTTP can be modified in transit, and modified code
could be made to upload what this version keeps local. The page detects its
own transport and shows a warning badge when it is not on HTTPS. Netlify,
Cloudflare Pages and GitHub Pages all give you HTTPS by default.

## What visitors get, and what they do not

Running in the browser means no law library is reachable, so of 25 checks:

- **13 run**: reporter exists, series was publishing in that year, volume is
  plausible, court matches the reporter, pincite could fall inside the
  opinion, decision predates the document, one citation maps to one case,
  `id.` has an antecedent, quotations carry citations, cross-references
  resolve, terms defined once and used.
- **12 are reported unverified**: whether the case exists, whether the quoted
  words are in the opinion, whether it has been overruled, whether a statute
  was amended.

The unverified ones are shown as `?` and never as passes, and the page says
plainly that nothing in the report establishes that a citation is real. That
honesty is the whole design: a tool that quietly implied verification it had
not performed would be worse than no tool.

## Coverage, measured

Run against the example brief, which has nine planted errors:

| Configuration | Checks that ran | Errors caught |
|---|---|---|
| Browser only, as shipped | 12 of 25 | 6 |
| Plus citation lookup deployed | **24 of 25** | **18** |

The browser-only column is not a broken tool, those 6 are real errors found
with no outside source at all, and they are the kind that get people
sanctioned. But if you want the full set, the lookup is the single change that
gets you there, and it takes about fifteen minutes.

### The fifteen-minute version

```bash
# 1. Get a CourtListener API token (free)
#    https://www.courtlistener.com/profile/apikeys/

# 2. Deploy the worker
cd site/proxy
npm install -g wrangler
wrangler kv namespace create CITE_KV
wrangler kv namespace create RATE_KV
wrangler secret put COURTLISTENER_TOKEN
wrangler deploy        # prints your worker URL
```

Then two edits:

```js
// site/config.js
citationProxy: "https://lawcitebuster-citations.<you>.workers.dev",
```

```html
<!-- site/index.html, in the CSP meta tag -->
connect-src 'self' https://cdn.jsdelivr.net https://lawcitebuster-citations.<you>.workers.dev;
```

That is the whole job. The checkbox under **More checks** becomes available,
still off by default.

### What that unlocks, and what stays unverified

Unlocked: `authority_exists`, `case_name_matches`, `year_matches`,
`court_matches`, `pincite_in_range`, and, because the worker returns opinion
text for citations that carry quotations, `quote_supported` and
`quote_is_current_text`. That last pair is the most valuable thing here: it
catches an invented quotation attached to a real, correctly-cited case.

Still unverified, with one partial exception: **subsequent treatment**. No
free source reports whether a case has been overruled. The package ships a
curated list of 38 well-known Supreme Court overrulings
(`lawcitebuster/data/treatment.json`), so `Chevron`, `Roe`, `Lemon`, `Abood`,
`Quill`, `Plessy` and the like now fail loudly instead of passing unremarked.
A case absent from that list stays unverified rather than passing, because the
list is partial by construction and absence from it proves nothing. Nothing
here replaces Shepard's, KeyCite or Bcite.

## Buying back the missing checks

Under **More checks** the page offers two ways to close that gap. Both are
off by default.

### Load your own authority list

A visitor with a JSON file of the authorities their matter relies on loads it
in the browser, exactly like the brief, and gets the whole suite, existence,
quotation accuracy, amendment history, with **no network access at all**.
This is the better option where it is available, because it costs nothing in
privacy. Record format is in the root README under "Law libraries"; the page
itself shows a sample.

A citation missing from the list is reported as unverified, not invented,
unless the list sets `{"comprehensive": true}`.

### Turn on the existence check

Set `citationProxy` in `config.js` to a deployed `proxy/worker.js`, and
visitors can opt in to having citations verified against CourtListener.

What travels is the result of a parse, not the document. `app.js` asks Python
for the bare citation strings first, POSTs only those, and then shows the
visitor the complete list of what left the tab. The worker refuses anything
that is not citation-shaped, so the endpoint cannot carry prose even if the
page were modified, see `proxy/README.md`.

Two things to know before enabling it:

1. **You must also widen the CSP.** `index.html` restricts `connect-src`, and
   the browser will block the lookup until the worker's origin is added. That
   friction is intentional: that line is what makes the privacy claim
   enforceable rather than a promise.
2. **It changes what the page promises.** The headline claim becomes "your
   document stays here" rather than "nothing leaves this tab". The checkbox
   label and the post-run panel are written to make that distinction clear,
   and the control is off by default so the choice is always the visitor's.

Even with it on, nothing here says whether a case is still good law.
CourtListener does not report overruling, so there is no check for it, and the
page's footer says it is not a citator.

## How the lookup merge works

The answers from the proxy are handed back to Python and replayed through the
ordinary check suite by `providers/prefetched.py`. That is deliberate: it
means `case_name_matches`: the check that catches a real citation carrying
the wrong case name, which is the most dangerous failure of all, runs the
same tested code in the browser as on the command line. No check logic lives
in JavaScript.

## Updating the checker

```bash
cd ..                                   # repo root
pip wheel . --no-build-isolation --no-deps -w site/vendor
```

Then bump `WHEEL` at the top of `app.js` to the new filename. The version
string in the footer comes from the package itself, so it updates on its own.

## Limits and known gaps

- **Scanned PDFs do not work.** There is no text to extract, and OCR would
  mean sending the page image somewhere, which defeats the point. The page
  says so instead of returning an empty, falsely clean report.
- **PDF text extraction is approximate.** `app.js` rebuilds lines from
  pdf.js's positioned glyph runs; unusual layouts, two-column briefs and
  tables can garble text and cost some citation recall. Word files and plain
  text are more reliable. A `.docx` is passed to Python as raw bytes and
  parsed by the standard library, footnotes included.
- **25 MB cap**, since everything runs in one tab.
- **No telemetry**, by construction. You will not know how many people used
  it or what broke. Adding analytics would mean adding an origin that
  receives data from the page, so weigh it against the promise on the page.

## What could not be tested

`lawcitebuster.web` is covered by 20 tests, and the whole Python/JS boundary is
one function, deliberately, so that the untested surface is small. But the
browser integration itself, Pyodide booting, `micropip` installing the
wheel, pdf.js extracting text, was written against the documented APIs and
could **not** be exercised, because the machine this was built on has no
access to the CDNs. Run the local server above before putting it in front of
anyone; if something is broken, it will be in that layer.

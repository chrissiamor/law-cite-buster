# Optional citation-lookup proxy

**Wired into the site, but off until you deploy it.** The front end calls
this endpoint when `citationProxy` is set in `site/config.js`; with it null,
which is the default, the option stays visible and disabled and the page
runs entirely offline. Turning it on is two edits and a deploy, and it is a
deliberate privacy decision: see below for exactly what travels.

## What it does

Accepts a list of citation strings and returns what CourtListener knows about
each. The document stays in the browser; only the citations travel.

```
POST /
{"citations": ["410 U.S. 113", "601 F.3d 1122"]}

{"results": [
  {"citation": "410 U.S. 113", "status": "found",
   "case_name": "Roe v. Wade", "court": "Supreme Court of the United States",
   "date_filed": "1973-01-22", "url": "https://www.courtlistener.com/..."},
  {"citation": "601 F.3d 1122", "status": "not_found",
   "detail": "CourtListener has no case at this citation"}
]}
```

## The property that makes it safe to deploy

Every input must match one regular expression:

```js
const CITATION_RE = /^\d{1,4} [A-Z][A-Za-z.' ]{0,18}(?:2d|3d|4th)? \d{1,5}$/;
```

Anything that fails it is rejected with a 400 before any outbound call and
without being logged. A body over 4 KB is rejected outright. So this endpoint
**cannot** carry a document, a paragraph, a party name or a client reference,
not as a matter of policy but as a matter of shape, even if the front end were
modified or hostile. That is a claim a reviewer can verify by reading one
line, which is the only kind of privacy claim worth making.

The gate is tested against prose, multi-line smuggling and appended text.

## Deploying it

```bash
npm install -g wrangler
wrangler kv namespace create CITE_KV      # lookup cache
wrangler kv namespace create RATE_KV      # per-IP rate limiting
wrangler secret put COURTLISTENER_TOKEN   # from courtlistener.com/profile/apikeys/
wrangler deploy
```

`wrangler.toml` is already in this folder. Fill in the two KV ids that the
`kv namespace create` commands print, and check ALLOWED_ORIGIN matches your
site's origin. The token does not go in that file: `wrangler secret put`
stores it encrypted, and this repository is public.

Both KV bindings are optional. Without `CITE_KV` nothing is cached and you
will hit CourtListener far harder; without `RATE_KV` there is no rate
limiting. Get a CourtListener token, unauthenticated callers are throttled,
and a public site without one will be blocked quickly and will be a poor
citizen of a free service that other people depend on.

Only conclusive answers are cached. An outage must not become a permanent
"unverified" for every later visitor.

## Then two edits in the site

```js
// site/config.js
citationProxy: "https://lawcitebuster-citations.<your-subdomain>.workers.dev",
```

```html
<!-- site/index.html, in the Content-Security-Policy meta -->
connect-src 'self' https://cdn.jsdelivr.net https://lawcitebuster-citations.<your-subdomain>.workers.dev;
```

Both are required. Setting the first without the second leaves the browser
blocking every request, which is the policy doing its job: widening what the
page may contact should be a visible edit, not a side effect of a config
value. The page says so when the lookup fails for that reason.

## Wiring it into the site

Four things, none of them done:

1. Add the endpoint URL to `app.js`.
2. Add an opt-in control. It must be **off by default** and must state
   plainly what leaves the browser, the citations, not the document, because
   the page's whole proposition is that nothing leaves. Changing that
   silently would be a betrayal of the one thing visitors are trusting.
3. After `analyze`, collect the citation strings from `report.subjects`, POST
   them, and merge the answers back into the findings list.
4. Update the page copy and the CSP `connect-src` to include the worker's
   origin. The CSP is what currently makes the privacy claim enforceable, so
   it must be widened deliberately and visibly, not by accident.

## What it still cannot tell you

CourtListener does not report subsequent treatment. This endpoint can confirm
a case exists and that the name matches; it cannot tell you the case is still
good law. `negative_treatment` stays unverified either way. Use a citator.

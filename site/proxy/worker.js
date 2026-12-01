/* Optional citation-lookup proxy, a Cloudflare Worker.
 *
 * OFF UNTIL DEPLOYED. The front end calls this endpoint only when
 * citationProxy is set in site/config.js, which ships as null, so the page
 * works without it. Deploying it is a deliberate decision with a privacy
 * cost. See proxy/README.md.
 *
 * What it is for: the browser-only build cannot ask a law library whether a
 * case exists, because reaching one means leaving the machine. This worker is
 * the narrowest possible hole in that wall. It accepts a list of *citations*
 * and returns what CourtListener knows about them.
 *
 * The safety property that makes it narrow:
 *
 *   Every input must match CITATION_RE, a strict <volume> <reporter> <page>
 *   shape of at most 48 characters. Anything else is rejected before any
 *   network call. So this endpoint structurally cannot carry a document, a
 *   paragraph, a client name, or a sentence, not merely "does not", but
 *   cannot, even if the front end were modified or malicious. A reviewer can
 *   confirm that by reading one regular expression.
 *
 * It also never logs request bodies, and holds the operator's CourtListener
 * token server-side so it is not exposed to the browser.
 */

const CITATION_RE = /^\d{1,4} [A-Z][A-Za-z.' ]{0,18}(?:2d|3d|[4-9]th)? \d{1,5}$/;

/* CourtListener looks up at most 60 valid citations a minute per account,
 * so the browser sends a long brief in batches of this size. */
const MAX_CITATIONS = 60;
const MAX_BODY_BYTES = 8192;

/* C.F.R. sections. Same structural rule as CITATION_RE: a title number from 1
 * to 50 and a section identifier, "60.4" or "1.501(c)(3)-1", and nothing that
 * could carry prose. Checked again in Python on the way back. */
const CFR_SECTION_RE = /^\d{1,5}\.\d{1,6}[A-Za-z0-9().\-]{0,20}$/;
const MAX_CFR = 25;
const ECFR = "https://www.ecfr.gov/api/versioner/v1";
const ECFR_TITLES_SECONDS = 60 * 60 * 6;
const CACHE_SECONDS = 60 * 60 * 24 * 7;
const RATE_LIMIT_PER_MINUTE = 60;

/* Opinion text, returned only for citations the caller says carry a
 * quotation. Quote verification is the most valuable check in the suite and
 * is impossible without the full text, but opinions can run to megabytes, so
 * it is opt-in per citation and capped.
 *
 * When the cap truncates an opinion, text_is_complete is false. That matters:
 * the checker reports a quote it cannot find in an incomplete text as
 * UNVERIFIED rather than as fabricated, so a truncation can never produce a
 * false accusation. */
const MAX_TEXT_BYTES = 400000;
const MAX_TEXT_CITATIONS = 25;

/* Opinion downloads per request. Each is a separate CourtListener call and a
 * large JSON body: a free CourtListener account allows about 5 such calls a
 * minute, and a free Worker has a small CPU budget per request, so 40 of
 * them in one batch crashed the Worker and lost every lookup in it. Quotes
 * are served first; a pincite past the cap is left unchecked (unverified),
 * and is picked up on a later run once the cache holds the others. */
const MAX_OPINION_FETCHES = 4;

function cors(origin, allowed) {
  const headers = {
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin"
  };
  if (allowed === "*" || (origin && allowed.split(",").map(s => s.trim()).includes(origin))) {
    headers["Access-Control-Allow-Origin"] = allowed === "*" ? "*" : origin;
  }
  return headers;
}

function json(body, status, extra) {
  return new Response(JSON.stringify(body), {
    status: status || 200,
    headers: Object.assign(
      { "Content-Type": "application/json", "Cache-Control": "no-store" },
      extra || {}
    )
  });
}

/* Normalize for caching so "410 U.S. 113" and "410 US 113" share an entry. */
/* Bump the version when a change makes earlier cached answers wrong. v2:
 * answers from before CourtListener's per-citation status was read could
 * have stored a rate-limited or unknown-reporter citation as not found. */
function cacheKey(citation) {
  return "cl2:" + citation.replace(/[.' ]/g, "").toLowerCase();
}

async function rateLimited(env, request) {
  if (!env.RATE_KV) return false; // no KV bound: rate limiting disabled
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const slot = Math.floor(Date.now() / 60000);
  const key = `rl:${ip}:${slot}`;
  const current = parseInt((await env.RATE_KV.get(key)) || "0", 10);
  if (current >= RATE_LIMIT_PER_MINUTE) return true;
  await env.RATE_KV.put(key, String(current + 1), { expirationTtl: 120 });
  return false;
}

function clHeaders(env) {
  const headers = {
    "Accept": "application/json",
    "User-Agent": "lawcitebuster-proxy/0.4 (+citation verification)"
  };
  if (env.COURTLISTENER_TOKEN) {
    headers["Authorization"] = "Token " + env.COURTLISTENER_TOKEN;
  }
  return headers;
}

function stripTags(markup) {
  let text = markup.replace(/<(script|style)[^>]*>[\s\S]*?<\/\1>/gi, " ");
  text = text.replace(/<br\s*\/?>|<\/p>|<\/div>/gi, "\n");
  text = text.replace(/<[^>]+>/g, " ");
  const entities = {
    "&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"',
    "&#8217;": "’", "&#8220;": "“", "&#8221;": "”", "&#39;": "'"
  };
  for (const [entity, char] of Object.entries(entities)) {
    text = text.split(entity).join(char);
  }
  return text.replace(/[ \t]+/g, " ");
}

/* Full opinion text for one cluster, for quote verification. */
async function fetchOpinions(clusterId, env, wantText) {
  if (!clusterId) return null;
  let response;
  try {
    // Page markers live in html_with_citations; the other fields are only
    // worth their size when the text itself is needed.
    const fields = wantText ? "plain_text,xml_harvard,html_with_citations,html"
                            : "html_with_citations";
    response = await fetch(
      "https://www.courtlistener.com/api/rest/v4/opinions/?cluster=" + encodeURIComponent(clusterId) +
        "&fields=" + fields,
      { headers: clHeaders(env) }
    );
  } catch (e) {
    return null;
  }
  if (!response.ok) return null;
  try {
    const payload = await response.json();
    return payload.results || [];
  } catch (e) {
    return null;
  }
}

function opinionTextFrom(records) {
  const chunks = [];
  for (const opinion of (records || [])) {
    for (const field of ["plain_text", "xml_harvard", "html_with_citations", "html"]) {
      if (opinion[field]) {
        chunks.push(field === "plain_text" ? opinion[field] : stripTags(opinion[field]));
        break;
      }
    }
  }
  if (!chunks.length) return null;
  const joined = chunks.join("\n\n");
  if (joined.length > MAX_TEXT_BYTES) {
    return { text: joined.slice(0, MAX_TEXT_BYTES), complete: false, truncated: true };
  }
  return { text: joined, complete: true, truncated: false };
}

/* The opinion's last page, read from its star pagination.
 *
 * Published opinions carry markers where each printed page begins,
 * <span class="star-pagination" citation-index="1" label="487">*487</span>,
 * one series per reporter the opinion is printed in. The last page is the
 * highest marker in the series for the reporter being cited.
 *
 * Which series that is gets decided by position rather than by the index
 * number: the cited reporter's markers start at or just after the opinion's
 * first page there. Another reporter's numbering, Supreme Court Reporter
 * pages against a U.S. Reports cite, starts hundreds of pages away and is
 * never mistaken for it. Markers repeat inside footnotes, which is why the
 * maximum is used and not the last one seen.
 *
 * No markers, as with many recent opinions taken from court websites, means
 * no range. The pincite check then stays unverified rather than guessing. */
function lastPageFrom(records, firstPage) {
  if (!Number.isInteger(firstPage)) return null;
  const series = {};
  for (const opinion of (records || [])) {
    const markup = opinion.html_with_citations || opinion.xml_harvard || "";
    for (const m of markup.matchAll(/<span[^>]*class="star-pagination"[^>]*>/g)) {
      const idx = (m[0].match(/citation-index="(\d+)"/) || [])[1] || "0";
      const label = parseInt((m[0].match(/label="(\d+)"/) || [])[1], 10);
      if (Number.isInteger(label)) (series[idx] = series[idx] || []).push(label);
    }
  }
  let best = null;
  for (const labels of Object.values(series)) {
    const lo = Math.min(...labels);
    const hi = Math.max(...labels);
    if (lo < firstPage || lo - firstPage > 25) continue;
    if (!best || lo < best.lo) best = { lo, hi };
  }
  return best ? best.hi : null;
}

/* Where the case begins in the cited reporter, from the case record itself.
 * Not the cited page: CourtListener resolves a page in the middle of an
 * opinion to that opinion, so "601 F.2d 1122" finds a case that begins at
 * 1116, and 1116 is the start of its range. */
function firstPageFrom(cluster, citation) {
  const m = /^(\d+) (.+) (\d+)$/.exec(citation);
  if (!m || !cluster) return null;
  const vol = parseInt(m[1], 10);
  const rep = normalizeCite(m[2]);
  for (const c of (cluster.citations || [])) {
    if (c && parseInt(c.volume, 10) === vol && normalizeCite(c.reporter) === rep) {
      const page = parseInt(c.page, 10);
      return Number.isInteger(page) ? page : null;
    }
  }
  return null;
}

/* One upstream request for the whole document, not one per citation.
 *
 * The citation-lookup endpoint reads a block of text and returns an entry for
 * every citation it finds in it, up to 250. Asking one at a time meant a
 * six-citation brief made six POSTs in the same second, which trips the
 * per-minute request throttle: the fifth and sixth came back 429 and were
 * reported unverified. One request carries the lot.
 *
 * This sends no more than it did before. The body is still only citation
 * strings, each already matched against CITATION_RE, joined by newlines. */
function normalizeCite(text) {
  return String(text || "").toLowerCase().replace(/[.\s]/g, "");
}

/* The date each title is current to. eCFR publishes on its own schedule, so
 * "today" is not a date it can answer for; asking for text as of a date it
 * has not reached returns an error. Cached for a few hours. */
async function ecfrTitleDates(env) {
  if (env.CITE_KV) {
    const hit = await env.CITE_KV.get("ecfr:titles", { type: "json" });
    if (hit) return hit;
  }
  const r = await fetch(ECFR + "/titles.json", { headers: { "Accept": "application/json",
    "User-Agent": "lawcitebuster-proxy/0.5 (+citation verification)" } });
  if (!r.ok) throw new Error("eCFR titles HTTP " + r.status);
  const body = await r.json();
  const dates = {};
  for (const t of (body.titles || [])) {
    if (t && t.number && t.up_to_date_as_of && !t.reserved) dates[String(t.number)] = t.up_to_date_as_of;
  }
  if (env.CITE_KV) {
    await env.CITE_KV.put("ecfr:titles", JSON.stringify(dates), { expirationTtl: ECFR_TITLES_SECONDS });
  }
  return dates;
}

/* Amendment history for each section, and its current text where a quotation
 * depends on it.
 *
 * The history is the list eCFR keeps of every version of the section: its
 * date, whether the change was substantive, and whether the section was
 * removed. The browser compares that against the document's date itself, so
 * the date the document speaks as of never leaves it.
 *
 * eCFR answers a section it has never had with 200 and an empty list, not a
 * 404, so "no versions" is what not_found means here. */
async function lookupCfr(items, env, withTextKeys) {
  let dates;
  try {
    dates = await ecfrTitleDates(env);
  } catch (e) {
    return items.map(i => ({ title: i.title, section: i.section, status: "unavailable",
      detail: "could not reach eCFR" }));
  }

  const headers = { "Accept": "application/json",
    "User-Agent": "lawcitebuster-proxy/0.5 (+citation verification)" };
  const out = [];

  for (const { title, section } of items) {
    const key = title + ":" + section;
    const asOf = dates[String(title)];
    if (!asOf) {
      out.push({ title, section, status: "not_found", detail: "eCFR does not publish title " + title });
      continue;
    }
    const wantText = withTextKeys.has(key);
    const ck = "ecfr:" + key + ":" + asOf + (wantText ? ":t" : "");

    if (env.CITE_KV) {
      const hit = await env.CITE_KV.get(ck, { type: "json" });
      if (hit) { out.push(Object.assign({ cached: true }, hit)); continue; }
    }

    let result;
    try {
      const v = await fetch(ECFR + "/versions/title-" + title + ".json?section=" +
        encodeURIComponent(section), { headers });
      if (v.status === 429) {
        result = { title, section, status: "unavailable", detail: "rate limited by eCFR" };
      } else if (!v.ok) {
        result = { title, section, status: "unavailable", detail: "eCFR HTTP " + v.status };
      } else {
        const body = await v.json();
        const versions = (body.content_versions || [])
          .filter(x => x && x.identifier === section && /^\d{4}-\d{2}-\d{2}$/.test(x.date || ""))
          .map(x => ({ date: x.date, substantive: x.substantive !== false, removed: !!x.removed }));
        if (!versions.length) {
          result = { title, section, status: "not_found",
            detail: "eCFR has no " + title + " C.F.R. \u00a7 " + section };
        } else {
          result = { title, section, status: "found", as_of: asOf, versions };
          if (wantText) {
            const f = await fetch(ECFR + "/full/" + asOf + "/title-" + title + ".xml?section=" +
              encodeURIComponent(section), { headers: { "User-Agent": headers["User-Agent"] } });
            if (f.ok) {
              const text = stripTags(await f.text()).replace(/\s+/g, " ").trim();
              result.text = text.slice(0, MAX_TEXT_BYTES);
              result.text_is_complete = text.length <= MAX_TEXT_BYTES;
            }
          }
        }
      }
    } catch (e) {
      result = { title, section, status: "unavailable", detail: "could not reach eCFR" };
    }

    if (env.CITE_KV && result.status !== "unavailable") {
      await env.CITE_KV.put(ck, JSON.stringify(result), { expirationTtl: CACHE_SECONDS });
    }
    out.push(result);
  }
  return out;
}

/* Page ranges from the Harvard Caselaw Access Project (CAP).
 *
 * CAP publishes, for every volume of published US case law through about
 * 2020, one small file listing each case's first and last page. One download
 * answers every citation in that volume, it needs no account, and it does
 * not count against CourtListener's small daily allowance. Requests carry
 * only a reporter and volume number. Each volume is reduced to a first-page
 * to last-page map and kept, so it is fetched once. */
const CAP = "https://static.case.law";
const MAX_CAP_FETCHES = 10;
const CAP_SECONDS = 60 * 60 * 24 * 30;

function pageKey(citation) {
  return "pg:" + citation.replace(/[.' ]/g, "").toLowerCase();
}

async function capReporterSlugs(env) {
  if (env.CITE_KV) {
    const hit = await env.CITE_KV.get("cap:reporters", { type: "json" });
    if (hit) return hit;
  }
  let list;
  try {
    const r = await fetch(CAP + "/ReportersMetadata.json");
    if (!r.ok) return null;
    list = await r.json();
  } catch (e) {
    return null;
  }
  const slugs = {};
  for (const rep of (Array.isArray(list) ? list : [])) {
    if (rep && rep.slug && rep.short_name) {
      const k = normalizeCite(rep.short_name);
      if (!slugs[k]) slugs[k] = rep.slug;
    }
  }
  if (env.CITE_KV) {
    await env.CITE_KV.put("cap:reporters", JSON.stringify(slugs), { expirationTtl: CAP_SECONDS });
  }
  return slugs;
}

/* {first page: last page} for one volume, {} when CAP has no such volume,
 * or null when it could not be asked (budget spent or network error). */
async function capVolume(slug, volume, env, budget) {
  const key = "cap:v:" + slug + ":" + volume;
  if (env.CITE_KV) {
    const hit = await env.CITE_KV.get(key, { type: "json" });
    if (hit) return hit;
  }
  if (budget.cap <= 0) return null;
  budget.cap -= 1;
  let cases;
  try {
    const r = await fetch(CAP + "/" + encodeURIComponent(slug) + "/" + volume + "/CasesMetadata.json");
    if (r.status === 404 || r.status === 403) {
      cases = [];
    } else if (!r.ok) {
      return null;
    } else {
      cases = await r.json();
    }
  } catch (e) {
    return null;
  }
  const map = {};
  for (const c of (Array.isArray(cases) ? cases : [])) {
    const first = parseInt(c && c.first_page, 10);
    const last = parseInt(c && c.last_page, 10);
    if (Number.isInteger(first) && Number.isInteger(last) && last >= first && !(first in map)) {
      map[first] = last;
    }
  }
  if (env.CITE_KV) {
    await env.CITE_KV.put(key, JSON.stringify(map), { expirationTtl: CAP_SECONDS });
  }
  return map;
}

/* Fill in first_page/last_page for found citations that need them:
 * remembered answer, then CAP, then the opinion's own page markers on
 * CourtListener, within budget. What is left is marked deferred, never
 * guessed. */
async function addPages(results, withPages, env, budget, clusterIds) {
  let slugs;
  for (const result of results) {
    if (result.status !== "found" || !withPages.has(result.citation) || result.pages_checked) continue;
    const pk = pageKey(result.citation);
    if (env.CITE_KV) {
      const hit = await env.CITE_KV.get(pk, { type: "json" });
      if (hit) {
        Object.assign(result, hit, { pages_checked: true });
        delete result.deferred;
        continue;
      }
    }
    let pages = null;
    const m = /^(\d+) (.+) (\d+)$/.exec(result.citation);
    if (m) {
      if (slugs === undefined) slugs = await capReporterSlugs(env);
      const slug = slugs && slugs[normalizeCite(m[2])];
      if (slug) {
        const map = await capVolume(slug, parseInt(m[1], 10), env, budget);
        const first = parseInt(m[3], 10);
        if (map && map[first]) {
          pages = { first_page: first, last_page: map[first], pages_source: "Caselaw Access Project" };
        } else if (map === null) {
          result.deferred = true;
          continue;
        }
      }
    }
    if (!pages) {
      const id = clusterIds.get(result.citation) || result.cluster_id;
      if (id && budget.opinions > 0) {
        budget.opinions -= 1;
        const records = await fetchOpinions(id, env, false);
        if (records) {
          const first = m ? parseInt(m[3], 10) : null;
          pages = { first_page: first, last_page: lastPageFrom(records, first),
                    pages_source: "CourtListener" };
        }
      }
    }
    if (pages) {
      Object.assign(result, pages, { pages_checked: true });
      delete result.deferred;
      if (env.CITE_KV) {
        await env.CITE_KV.put(pk, JSON.stringify(pages), { expirationTtl: CAP_SECONDS });
      }
    } else {
      result.deferred = true;
    }
  }
}

async function lookupAll(citations, env, withText, withPages) {
  const results = [];
  const misses = [];
  const budget = { opinions: MAX_OPINION_FETCHES, cap: MAX_CAP_FETCHES };
  const clusterIds = new Map();

  for (const citation of citations) {
    if (env.CITE_KV) {
      const hit = await env.CITE_KV.get(cacheKey(citation), { type: "json" });
      // A cached answer that lacks text this request needs is refetched.
      // Page ranges are kept separately and added below.
      if (hit && (!withText.has(citation) || hit.text)) {
        results.push(Object.assign({ cached: true }, hit));
        continue;
      }
    }
    misses.push(citation);
  }
  if (!misses.length) {
    await addPages(results, withPages, env, budget, clusterIds);
    return results;
  }
  misses.sort((a, b) => (withText.has(b) ? 1 : 0) - (withText.has(a) ? 1 : 0));

  const headers = Object.assign(
    { "Content-Type": "application/x-www-form-urlencoded" },
    clHeaders(env)
  );

  let response;
  try {
    response = await fetch("https://www.courtlistener.com/api/rest/v4/citation-lookup/", {
      method: "POST",
      headers,
      body: "text=" + encodeURIComponent(misses.join("\n\n"))
    });
  } catch (e) {
    return results.concat(misses.map(c =>
      ({ citation: c, status: "unavailable", detail: "could not reach CourtListener" })));
  }

  if (!response.ok) {
    if (response.status === 429) {
      let wait = 60;
      try {
        const b = await response.json();
        const until = b && b.wait_until ? Date.parse(b.wait_until) : NaN;
        if (!isNaN(until)) wait = Math.ceil((until - Date.now()) / 1000);
      } catch (e) { /* keep the default */ }
      const header = parseInt(response.headers.get("Retry-After") || "", 10);
      if (!isNaN(header)) wait = header;
      results.rateLimited = Math.min(Math.max(wait, 5), 120);
    }
    const detail = response.status === 429
      ? "CourtListener's per-minute limit was reached"
      : "CourtListener returned HTTP " + response.status;
    const out = results.concat(misses.map(c => ({ citation: c, status: "unavailable", detail })));
    out.rateLimited = results.rateLimited;
    return out;
  }

  let payload;
  try {
    payload = await response.json();
  } catch (e) {
    return results.concat(misses.map(c =>
      ({ citation: c, status: "unavailable", detail: "unreadable upstream response" })));
  }

  // Index the response by every spelling of a citation it offers, so a
  // normalized reply still lands on the citation that was asked about.
  const byCite = new Map();
  for (const entry of (Array.isArray(payload) ? payload : [payload])) {
    if (!entry || typeof entry !== "object") continue;
    const keys = [entry.citation].concat(entry.normalized_citations || []);
    for (const key of keys) {
      const k = normalizeCite(key);
      if (k && !byCite.has(k)) byCite.set(k, entry);
    }
  }

  for (const citation of misses) {
    const entry = byCite.get(normalizeCite(citation));
    let result;

    // CourtListener answers each citation with its own status. Only 404 means
    // it read a valid citation and has no case there. 400 is a reporter it
    // does not know, 429 is past its per-request cap, and a citation missing
    // from the reply was not read as a case citation at all (a statute, say).
    // None of those says the case does not exist, so none may report it fake.
    const code = entry ? Number(entry.status) : NaN;
    if (!entry) {
      result = { citation, status: "unavailable",
        detail: "CourtListener did not read this as a case citation" };
    } else if (code === 400) {
      result = { citation, status: "unavailable",
        detail: "CourtListener does not recognize this reporter" };
    } else if (code === 429) {
      result = { citation, status: "unavailable",
        detail: "over CourtListener's per-request limit" };
    } else if (code === 404) {
      result = { citation, status: "not_found", detail: "CourtListener has no case at this citation" };
    } else if (code !== 200 && code !== 300) {
      result = { citation, status: "unavailable",
        detail: "CourtListener returned status " + entry.status };
    } else {
      const clusters = entry.clusters || [];
      if (clusters.length) {
        const c = clusters[0];
        const court = c.court && typeof c.court === "object"
          ? (c.court.full_name || c.court.short_name || null)
          : (c.court || null);
        result = {
          citation,
          status: "found",
          case_name: c.case_name || c.case_name_full || null,
          court,
          date_filed: c.date_filed || null,
          cluster_id: c.id || null,
          url: c.absolute_url
            ? (c.absolute_url.startsWith("/")
                ? "https://www.courtlistener.com" + c.absolute_url
                : c.absolute_url)
            : null
        };
        const wantText = withText.has(citation);
        const wantPages = withPages.has(citation);
        clusterIds.set(citation, c.id);
        if (wantText && budget.opinions <= 0) {
          result.deferred = true;
        } else if (wantText) {
          budget.opinions -= 1;
          // The same records carry the page markers, so a quote's opinion
          // also answers its pincite for free.
          const records = await fetchOpinions(c.id, env, true);
          if (records) {
            const body = opinionTextFrom(records);
            if (body) {
              result.text = body.text;
              result.text_is_complete = body.complete;
              result.truncated = body.truncated;
            }
          }
          if (records && wantPages) {
            const first = firstPageFrom(c, citation);
            result.first_page = first;
            result.last_page = lastPageFrom(records, first);
            result.pages_source = "CourtListener";
            result.pages_checked = true;
          }
        }
      } else {
        result = { citation, status: "not_found", detail: "CourtListener has no case at this citation" };
      }
    }

    if (env.CITE_KV && result.status !== "unavailable" && !result.deferred) {
      // Page ranges live under their own key (see addPages).
      const { cached, deferred, first_page, last_page, pages_checked, pages_source,
              ...storable } = result;
      await env.CITE_KV.put(cacheKey(citation), JSON.stringify(storable), {
        expirationTtl: CACHE_SECONDS
      });
    }
    results.push(result);
  }

  await addPages(results, withPages, env, budget, clusterIds);
  return results;
}


export default {
  /* Any crash still answers with CORS headers and a reason. Without them the
   * browser sees only "failed to fetch" and the whole batch is lost with no
   * explanation. */
  async fetch(request, env) {
    try {
      return await handle(request, env);
    } catch (e) {
      const corsHeaders = cors(request.headers.get("Origin"), env.ALLOWED_ORIGIN || "*");
      return json({ error: "The lookup service failed: " + ((e && e.message) || e) },
        500, corsHeaders);
    }
  }
};

async function handle(request, env) {
  {
    const allowed = env.ALLOWED_ORIGIN || "*";
    const origin = request.headers.get("Origin");
    const corsHeaders = cors(origin, allowed);

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders });
    }
    if (request.method !== "POST") {
      return json({ error: "POST a JSON body of {\"citations\": [...]}." }, 405, corsHeaders);
    }

    const declared = parseInt(request.headers.get("Content-Length") || "0", 10);
    if (declared > MAX_BODY_BYTES) {
      return json({ error: "Body too large. This endpoint accepts citations, not documents." },
        413, corsHeaders);
    }

    const raw = await request.text();
    if (raw.length > MAX_BODY_BYTES) {
      return json({ error: "Body too large. This endpoint accepts citations, not documents." },
        413, corsHeaders);
    }

    let body;
    try {
      body = JSON.parse(raw);
    } catch (e) {
      return json({ error: "Malformed JSON." }, 400, corsHeaders);
    }

    const citations = Array.isArray(body && body.citations) ? body.citations : [];
    const cfrRaw = Array.isArray(body && body.cfr) ? body.cfr : [];
    if (!citations.length && !cfrRaw.length) {
      return json({ error: "Expected {\"citations\": [\"410 U.S. 113\", ...]} and/or " +
        "{\"cfr\": [{\"title\": 40, \"section\": \"60.4\"}]}." }, 400, corsHeaders);
    }
    if (cfrRaw.length > MAX_CFR) {
      return json({ error: "At most " + MAX_CFR + " C.F.R. sections per request." }, 413, corsHeaders);
    }
    // The same structural guarantee for regulations: a title number and a
    // section identifier per item, or the whole request is refused.
    const cfr = [];
    for (const item of cfrRaw) {
      const title = item && Number.isInteger(item.title) ? item.title : NaN;
      const section = item && typeof item.section === "string" ? item.section.trim() : "";
      if (!(title >= 1 && title <= 50) || section.length > 32 || !CFR_SECTION_RE.test(section)) {
        return json({ error: "Only C.F.R. title and section numbers are accepted.",
          expected_shape: "{\"title\": 40, \"section\": \"60.4\"}" }, 400, corsHeaders);
      }
      cfr.push({ title, section });
    }
    const cfrKeys = new Set(cfr.map(i => i.title + ":" + i.section));
    const cfrWithText = new Set(
      (Array.isArray(body && body.cfr_with_text) ? body.cfr_with_text : [])
        .filter(k => typeof k === "string" && cfrKeys.has(k))
        .slice(0, MAX_TEXT_CITATIONS)
    );
    if (citations.length > MAX_CITATIONS) {
      return json({ error: "At most " + MAX_CITATIONS + " citations per request." },
        413, corsHeaders);
    }

    // The structural guarantee. Anything that is not citation-shaped is
    // refused here, before any outbound call and without being logged.
    const rejected = [];
    const accepted = [];
    for (const item of citations) {
      if (typeof item === "string" && item.length <= 48 && CITATION_RE.test(item.trim())) {
        accepted.push(item.trim());
      } else {
        rejected.push(typeof item === "string" ? item.slice(0, 24) : typeof item);
      }
    }
    // Anything not citation-shaped is dropped here and never sent upstream.
    // It is answered as unavailable rather than failing the whole request,
    // so one odd reporter cannot leave every other citation unchecked.
    const refused = citations
      .filter(item => typeof item === "string" && item.length <= 48 &&
                      !CITATION_RE.test(item.trim()))
      .map(item => ({ citation: item.trim(), status: "unavailable",
                      detail: "not in a form the lookup service accepts" }));

    if (await rateLimited(env, request)) {
      return json({ error: "Too many requests. Try again in a minute." }, 429, corsHeaders);
    }

    /* Which citations should come back with full opinion text. Validated
     * through the same gate: the caller names citations, never content. */
     const withTextRaw = Array.isArray(body && body.with_text) ? body.with_text : [];
     const withText = new Set(
       withTextRaw
         .filter(s => typeof s === "string" && s.length <= 48 && CITATION_RE.test(s.trim()))
         .map(s => s.trim())
         .slice(0, MAX_TEXT_CITATIONS)
     );

    /* Which citations carry a pincite, and so need the opinion's page range.
     * Same gate as with_text: citation strings only, and only ones being
     * looked up in this request. */
    const acceptedSet = new Set(accepted);
    const withPages = new Set(
      (Array.isArray(body && body.with_pages) ? body.with_pages : [])
        .filter(c => typeof c === "string" && c.length <= 48 && CITATION_RE.test(c.trim()))
        .map(c => c.trim())
        .filter(c => acceptedSet.has(c))
        .slice(0, MAX_CITATIONS)
    );

    const unique = Array.from(new Set(accepted));
    const results = unique.length ? await lookupAll(unique, env, withText, withPages) : [];
    const retryAfter = results.rateLimited || 0;
    const uniqueCfr = Array.from(new Map(cfr.map(i => [i.title + ":" + i.section, i])).values());
    const statutes = uniqueCfr.length ? await lookupCfr(uniqueCfr, env, cfrWithText) : [];

    return json({
      results: results.concat(refused),
      statutes,
      retry_after: retryAfter || undefined,
      note: "Existence and metadata, plus opinion text where requested. " +
            "CourtListener does not report whether a case has been overruled, " +
            "so this endpoint cannot tell you an authority is still good law."
    }, 200, corsHeaders);
  }
}

/* No named exports. Cloudflare reads every named export of a Worker module
 * as an additional entrypoint, and expects each to be a class extending
 * WorkerEntrypoint or DurableObject. Exporting plain constants here made the
 * dashboard reject the deploy with "The Worker deploy did not complete."
 * These were only ever test hooks and nothing imported them. */

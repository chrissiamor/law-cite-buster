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
/* The US Code, public laws and the Statutes at Large, through GovInfo's
 * public link service (U.S. Government Publishing Office). No key needed.
 *
 * Measured behavior: a section, law or page that exists answers 302 to its
 * official text; one that does not answers 400. Coverage limits matter for
 * honesty:
 *   - U.S. Code: the current published edition. A 400 means the section is
 *     not in it (repealed, renumbered, or never existed), reported as such.
 *   - Public laws: GovInfo starts at the 104th Congress (1995). Earlier laws
 *     are unverified, never "not found".
 *   - Statutes at Large: volumes 65 (1951) on, and only the page a law
 *     begins on. A miss is unverified, because a cite to a later page of a
 *     law is not a fake.
 * Only numbers go out: title and section, Congress and law number, volume
 * and page, each checked against a strict pattern before any request. */
const GOVINFO = "https://www.govinfo.gov/link/";
const MAX_GOVINFO = 12;
const USC_SECTION_RE = /^\d{1,5}[A-Za-z]{0,4}(?:-\d{1,4}[A-Za-z]{0,3})?$/;

function govinfoItem(item) {
  if (!item || typeof item !== "object") return null;
  const kind = item.kind;
  if (kind === "usc") {
    const title = item.title, section = typeof item.section === "string" ? item.section.trim() : "";
    if (Number.isInteger(title) && title >= 1 && title <= 54 && USC_SECTION_RE.test(section)) {
      return { kind, title, section, key: "usc:" + title + ":" + section };
    }
  } else if (kind === "plaw") {
    const congress = item.congress, number = item.number;
    if (Number.isInteger(congress) && congress >= 1 && congress <= 130 &&
        Number.isInteger(number) && number >= 1 && number <= 9999) {
      return { kind, congress, number, key: "plaw:" + congress + ":" + number };
    }
  } else if (kind === "stat") {
    const volume = item.volume, page = item.page;
    if (Number.isInteger(volume) && volume >= 1 && volume <= 200 &&
        Number.isInteger(page) && page >= 1 && page <= 99999) {
      return { kind, volume, page, key: "stat:" + volume + ":" + page };
    }
  }
  return null;
}

function unescapeHtml(t) {
  return t.replace(/&nbsp;|&#160;/g, " ").replace(/&hellip;/g, "\u2026")
    .replace(/&lsquo;/g, "\u2018").replace(/&rsquo;/g, "\u2019")
    .replace(/&ldquo;/g, "\u201c").replace(/&rdquo;/g, "\u201d").replace(/&mdash;/g, "—").replace(/&ndash;/g, "–")
    .replace(/&sect;/g, "§").replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&")
    .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(parseInt(n, 10)));
}

/* What a U.S. Code section page says about itself: the date it is current
 * through, whether its heading marks it repealed, the years in its
 * Amendments note, and (only when a quotation needs it) the section text. */
function parseUscPage(html, wantText) {
  const out = {};
  const through = /currentthrough:(\d{4})(\d{2})(\d{2})/.exec(html);
  if (through) out.as_of = through[1] + "-" + through[2] + "-" + through[3];
  const head = /<h3[^>]*class="section-head"[^>]*>([\s\S]*?)<\/h3>/.exec(html);
  const heading = head ? unescapeHtml(head[1].replace(/<[^>]+>/g, "")).trim() : "";
  out.heading = heading.slice(0, 200);
  const status = /^\S*\s*[\w–-]+\.\s*(Repealed|Omitted|Transferred|Renumbered)\b/i.exec(heading);
  if (status) out.repealed = status[1].toLowerCase();
  const a = html.indexOf("field-start:amendment-note");
  if (a >= 0) {
    const b = html.indexOf("field-end:amendment-note", a);
    const note = html.slice(a, b > a ? b : a + 200000);
    const years = new Set();
    for (const m of note.matchAll(/<b>((?:17|18|19|20)\d{2})<\/b>/g)) years.add(m[1]);
    out.amendment_years = Array.from(years).sort();
  } else {
    out.amendment_years = [];
  }
  if (wantText && head) {
    const start = head.index + head[0].length;
    let end = html.indexOf('class="source-credit"', start);
    if (end < 0) end = html.indexOf("field-start:", start + 1);
    const body = html.slice(start, end > start ? end : start + 400000);
    out.text = unescapeHtml(body.replace(/<[^>]+>/g, " ")).replace(/\s+/g, " ").trim().slice(0, 400000);
    out.text_is_complete = out.text.length < 400000;
  }
  return out;
}

async function lookupGovinfo(items, env, withText) {
  const out = [];
  for (const it of items) {
    const base = it.kind === "usc" ? { kind: "usc", title: it.title, section: it.section }
      : it.kind === "plaw" ? { kind: "plaw", congress: it.congress, number: it.number }
      : { kind: "stat", volume: it.volume, page: it.page };
    const wantText = it.kind === "usc" && withText.has(it.key);
    const ck = "gi2:" + it.key;
    if (env.CITE_KV) {
      const hit = await env.CITE_KV.get(ck, { type: "json" });
      if (hit && (!wantText || hit.text || hit.status !== "found")) {
        out.push(Object.assign({}, base, hit, { cached: true }));
        continue;
      }
    }
    if (it.kind === "plaw" && it.congress < 104) {
      out.push(Object.assign(base, { status: "unavailable",
        detail: "GovInfo has public laws from the 104th Congress (1995) on, so this older law could not be checked" }));
      continue;
    }
    if (it.kind === "stat" && it.volume < 65) {
      out.push(Object.assign(base, { status: "unavailable",
        detail: "GovInfo has the Statutes at Large from volume 65 (1951) on, so this volume could not be checked" }));
      continue;
    }
    const path = it.kind === "usc" ? "uscode/" + it.title + "/" + encodeURIComponent(it.section)
      : it.kind === "plaw" ? "plaw/" + it.congress + "/public/" + it.number
      : "statute/" + it.volume + "/" + it.page;
    let result;
    try {
      // The U.S. Code page is read, so ask for HTML. Public laws and the
      // Statutes at Large only need to exist, and older volumes are
      // published as PDF only, so ask for the default (PDF) link, which is
      // never downloaded: the redirect alone is the answer.
      const r = await fetch(GOVINFO + path + (it.kind === "usc" ? "?link-type=html" : ""),
        { redirect: "manual" });
      const location = r.headers.get("Location");
      if (r.status >= 300 && r.status < 400 && location) {
        const url = new URL(location, GOVINFO).toString();
        result = { status: "found", url };
        if (it.kind === "stat") {
          // Which public law is printed here, from the page's catalog record
          // (small XML). Lets an older public law, before GovInfo's public
          // law collection begins, be confirmed through its own Statutes at
          // Large citation. Best effort: nothing found means nothing claimed.
          try {
            const mods = await fetch(GOVINFO + path + "?link-type=mods");
            if (mods.ok) {
              const xml = (await mods.text()).slice(0, 200000);
              const laws = new Set();
              for (const m of xml.matchAll(/(?:Public\s+Law|Pub\.?\s*L\.?)\s*(?:No\.?\s*)?(\d{1,3})\s*[-\u2010-\u2014]\s*(\d{1,4})/gi)) {
                laws.add(parseInt(m[1], 10) + "-" + parseInt(m[2], 10));
              }
              for (const m of xml.matchAll(/congress="(\d{1,3})"[^>]*number="(\d{1,4})"/gi)) {
                laws.add(parseInt(m[1], 10) + "-" + parseInt(m[2], 10));
              }
              if (laws.size) result.public_laws = Array.from(laws).slice(0, 20);
            }
          } catch (e) { /* the page is still found */ }
        }
        if (it.kind === "usc") {
          const page = await fetch(url);
          if (page.ok) {
            Object.assign(result, parseUscPage(await page.text(), wantText));
          } else {
            result = { status: "unavailable", detail: "GovInfo listed the section but its text did not load" };
          }
        }
      } else if (r.status === 400 || r.status === 404) {
        result = it.kind === "usc"
          ? { status: "not_found",
              detail: "GovInfo's current edition of the U.S. Code has no such section. It may have " +
                      "been repealed or renumbered, or never existed" }
          : it.kind === "plaw"
          ? { status: "not_found", detail: "GovInfo has no public law with that number" }
          : { status: "unavailable",
              detail: "no law in GovInfo's Statutes at Large begins on that page; a law is cited " +
                      "by the page it starts on, so check the page" };
      } else {
        result = { status: "unavailable", detail: "GovInfo answered HTTP " + r.status };
      }
    } catch (e) {
      result = { status: "unavailable", detail: "could not reach GovInfo" };
    }
    if (env.CITE_KV && result.status !== "unavailable") {
      await env.CITE_KV.put(ck, JSON.stringify(result),
        { expirationTtl: result.status === "found" ? 60 * 60 * 24 * 7 : 60 * 60 * 24 });
    }
    out.push(Object.assign(base, result));
  }
  return out;
}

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
    // A range with no last page (opinion markers that ran out) is worth a
    // second source; a complete one is not.
    if (result.status !== "found" || !withPages.has(result.citation) ||
        (result.pages_checked &&
         (result.last_page != null || result.pages_source === "CourtListener"))) continue;
    const pk = pageKey(result.citation);
    if (env.CITE_KV) {
      const hit = await env.CITE_KV.get(pk, { type: "json" });
      if (hit && (hit.last_page != null || hit.pages_source === "CourtListener")) {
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
    const govRaw = Array.isArray(body && body.govinfo) ? body.govinfo : [];
    if (govRaw.length > MAX_GOVINFO) {
      return json({ error: "At most " + MAX_GOVINFO + " U.S. Code, public law or Statutes at " +
        "Large citations per request." }, 413, corsHeaders);
    }
    const gov = [];
    for (const item of govRaw) {
      const ok = govinfoItem(item);
      if (!ok) {
        return json({ error: "Only U.S. Code title and section, public law, and Statutes at " +
          "Large volume and page numbers are accepted." }, 400, corsHeaders);
      }
      gov.push(ok);
    }
    const govKeys = new Set(gov.map(i => i.key));
    const govWithText = new Set(
      (Array.isArray(body && body.govinfo_with_text) ? body.govinfo_with_text : [])
        .filter(k => typeof k === "string" && govKeys.has(k))
        .slice(0, MAX_TEXT_CITATIONS)
    );
    if (!citations.length && !cfrRaw.length && !gov.length) {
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
    const uniqueGov = Array.from(new Map(gov.map(i => [i.key, i])).values());
    const govinfo = uniqueGov.length ? await lookupGovinfo(uniqueGov, env, govWithText) : [];

    return json({
      results: results.concat(refused),
      statutes,
      govinfo,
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

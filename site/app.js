/* Law-Cite-Buster front end.
 *
 * Tries to run the real checker: Pyodide from jsDelivr, then the wheel served
 * from this page's own origin. If either is unavailable it falls back to a
 * stored result for the sample brief, so the interface is always explorable.
 * The banner says which mode it is in rather than letting a stored result
 * pass for a live one.
 */
(function () {
  "use strict";

  var PY = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";
  // Rewritten by .github/workflows/pages.yml to the wheel it just built.
  var WHEEL = "vendor/law_cite_buster-0.7.0-py3-none-any.whl";
  var MAX = 25 * 1024 * 1024;

  var el = function (id) { return document.getElementById(id); };
  var state = {
    py: null, booting: null, live: null, report: null, filter: "all",
    filename: null, corpusJson: null, sentCitations: null, stored: null
  };

  var LABEL = { fail: "FAIL", warn: "WARN", skip: "UNVERIFIED", pass: "PASS" };
  var GLYPH = { fail: "\u2715", warn: "!", skip: "?", pass: "\u2713" };

  /* ---------------- optional citation lookup ----------------
   *
   * Five checks cannot be answered from data bundled with the page, because
   * answering them means asking a law library whether a case exists. That is
   * the one thing this page otherwise never does, so it is opt-in, off by
   * default, and routed through a proxy that structurally cannot carry a
   * document: see site/proxy/worker.js and its CITATION_RE.
   *
   * A failed lookup must never become a pass. Every path out of here either
   * returns real answers or returns null and sets lookupWarning, and null
   * leaves those checks reporting UNVERIFIED exactly as they do offline. */

  var CONFIG = (typeof window !== "undefined" && window.LAWCITEBUSTER_CONFIG) || {};
  var lookupWarning = null;
  var lookupError = null;

  function proxyUrl() {
    var url = CONFIG.citationProxy;
    return (typeof url === "string" && /^https:\/\//.test(url)) ? url : null;
  }

  function lookupFailureMessage(err) {
    var message = (err && err.message) ? err.message : String(err);
    if (/Failed to fetch|NetworkError|load failed/i.test(message)) {
      return "The existence check could not run: the lookup service was " +
        "unreachable. If you have just configured it, check that its origin " +
        "is also listed in this page's Content Security Policy. Everything " +
        "below is the offline result, so those citations are unverified.";
    }
    return "The existence check could not run (" + message + "). Everything " +
      "below is the offline result, so those citations are unverified.";
  }

  /* CourtListener looks up at most 60 citations a minute, and the Worker
   * takes 60 per request, so a long brief goes in batches. When CourtListener
   * says to wait, this waits and retries that batch once; anything still not
   * looked up stays unverified, never passed. */
  var BATCH = 60;
  function postLookup(url, payload) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (response) {
      if (!response.ok) {
        return response.json().catch(function () { return {}; })
          .then(function (body) {
            throw new Error(body.error || ("lookup service returned " + response.status));
          });
      }
      return response.json();
    });
  }
  function sleep(seconds, label) {
    return new Promise(function (resolve) {
      var left = seconds;
      (function tick() {
        if (left <= 0) { resolve(); return; }
        status(label + " CourtListener allows 60 lookups a minute, so " +
               "continuing in " + left + " seconds\u2026", { progress: .93 });
        left -= 1;
        setTimeout(tick, 1000);
      })();
    });
  }
  /* The lookup service fills in page ranges and opinion text a slice at a
   * time (each volume or opinion is downloaded once and then remembered),
   * and marks the rest "deferred". Ask again for those until none are left
   * or a round makes no progress. Each round is cheap: the cases' existence
   * is already remembered, so CourtListener's per-minute limit is not used. */
  var MAX_ROUNDS = 8;
  function followUp(url, results, needText, needPages) {
    var byCite = {};
    results.forEach(function (r) { if (r && r.citation) byCite[r.citation] = r; });
    var round = 0;
    function pending() {
      return Object.keys(byCite).filter(function (c) { return byCite[c].deferred; });
    }
    function step(before) {
      var left = pending();
      if (!left.length || round >= MAX_ROUNDS || left.length >= before) {
        return Promise.resolve(Object.keys(byCite).map(function (c) { return byCite[c]; }));
      }
      round += 1;
      var total = Object.keys(byCite).length;
      status("Checking page numbers and quotations: " + (total - left.length) +
             " of " + total + " done\u2026", { progress: .95 });
      var chunks = [];
      for (var i = 0; i < left.length; i += BATCH) chunks.push(left.slice(i, i + BATCH));
      var chain = Promise.resolve();
      chunks.forEach(function (chunk) {
        chain = chain.then(function () {
          var inChunk = {};
          chunk.forEach(function (c) { inChunk[c] = true; });
          return postLookup(url, {
            citations: chunk,
            with_text: needText.filter(function (c) { return inChunk[c]; }),
            with_pages: needPages.filter(function (c) { return inChunk[c]; }),
            cfr: [], cfr_with_text: []
          }).then(function (body) {
            ((body && body.results) || []).forEach(function (r) {
              if (r && r.citation && r.status === "found") byCite[r.citation] = r;
            });
            if (body && body.retry_after) {
              return sleep(Math.min(body.retry_after, 70), "Waiting on CourtListener.");
            }
          }, function () { /* keep what we have; the rest stays unverified */ });
        });
      });
      return chain.then(function () { return step(left.length); });
    }
    return step(Infinity);
  }

  /* GovInfo answers one U.S. Code section, public law or Statutes at Large
   * page per request upstream, so these go in small batches of their own. A
   * batch that fails leaves its items unverified; it never stops the rest. */
  var GOV_BATCH = 12;
  function govLabel(g) {
    if (g.kind === "usc") return g.title + " U.S.C. \u00a7 " + g.section;
    if (g.kind === "plaw") return "Pub. L. No. " + g.congress + "-" + g.number;
    return g.volume + " Stat. " + g.page;
  }
  function lookupGovinfo(url, gov, needText) {
    if (!gov.length) return Promise.resolve(null);
    var out = [], chain = Promise.resolve();
    for (var i = 0; i < gov.length; i += GOV_BATCH) {
      (function (chunk) {
        chain = chain.then(function () {
          var keys = {};
          chunk.forEach(function (g) { keys[g.key] = true; });
          return postLookup(url, {
            govinfo: chunk.map(function (g) {
              var item = { kind: g.kind };
              if (g.kind === "usc") { item.title = g.title; item.section = g.section; }
              else if (g.kind === "plaw") { item.congress = g.congress; item.number = g.number; }
              else { item.volume = g.volume; item.page = g.page; }
              return item;
            }),
            govinfo_with_text: needText.filter(function (k) { return keys[k]; })
          }).then(function (body) {
            out = out.concat((body && body.govinfo) || []);
          }, function () { /* those stay unverified */ });
        });
      })(gov.slice(i, i + GOV_BATCH));
    }
    return chain.then(function () { return out.length ? out : null; });
  }

  function lookupInBatches(url, citations, needText, needPages, cfr, cfrNeedText) {
    var batches = [];
    for (var i = 0; i < citations.length; i += BATCH) {
      batches.push(citations.slice(i, i + BATCH));
    }
    if (!batches.length) batches.push([]);
    var results = [], statutes = null, chain = Promise.resolve();
    var failed = 0, lastError = null;
    batches.forEach(function (batch, n) {
      chain = chain.then(function () {
        var inBatch = {};
        batch.forEach(function (c) { inBatch[c] = true; });
        var payload = {
          citations: batch,
          with_text: needText.filter(function (c) { return inBatch[c]; }),
          with_pages: needPages.filter(function (c) { return inBatch[c]; }),
          cfr: n === 0 ? cfr.map(function (c) { return { title: c.title, section: c.section }; }) : [],
          cfr_with_text: n === 0 ? cfrNeedText : []
        };
        var label = batches.length > 1
          ? "Looked up " + Math.min(n * BATCH, citations.length) + " of " +
            citations.length + " citations."
          : "";
        status((label ? label + " " : "") + "Looking up citations\u2026", { progress: .93 });
        return postLookup(url, payload).then(function (body) {
          if (!body.retry_after) return body;
          return sleep(body.retry_after, label || "Waiting on CourtListener.").then(function () {
            payload.cfr = []; payload.cfr_with_text = [];
            return postLookup(url, payload).then(function (again) {
              again.statutes = body.statutes;
              return again;
            });
          });
        }).then(function (body) {
          results = results.concat((body && body.results) || []);
          if (n === 0) statutes = (body && body.statutes) || null;
        }, function (err) {
          // Keep what earlier batches found; this batch stays unverified.
          failed += batch.length;
          lastError = err;
        });
      });
    });
    return chain.then(function () {
      return followUp(url, results, needText, needPages);
    }).then(function (merged) {
      results = merged;
      if (failed && !results.length && !statutes) throw lastError;
      if (failed) {
        lookupWarning = failed + " of " + citations.length + " citations could not " +
          "be looked up (" + ((lastError && lastError.message) || lastError) +
          "). Those are marked unverified.";
      }
      return { results: results.length ? results : null, statutes: statutes };
    });
  }

  /* Two steps on purpose. Python parses the document and hands back bare
   * citation strings; those strings, and nothing else, are what gets POSTed.
   * The document cannot reach the network call because it is never in the
   * payload: the payload is built from the parse result. */
  function maybeLookup(text) {
    var url = proxyUrl();
    state.sentCitations = null;
    if (!url) { return Promise.resolve(null); }

    var py = state.py;
    py.globals.set("_scan", JSON.stringify({ text: text }));
    return py.runPythonAsync("web.extract_citations_json(_scan)")
      .then(function (raw) {
        py.globals.set("_scan", null);
        var parsed = JSON.parse(raw) || {};
        var citations = parsed.citations || [];
        // Opinion text is asked for only where a quotation hangs off the
        // citation: opinions are large and most citations do not need one.
        var needText = parsed.need_text || [];
        // Citations with a pincite also need the opinion's page range, which
        // costs a fetch of the opinion, so only those are asked for.
        var needPages = parsed.need_pages || [];
        // C.F.R. sections go to eCFR through the same proxy. Each is a title
        // number and a section number, nothing more; the document's date
        // stays here, because the comparison against it happens in Python.
        var cfr = parsed.cfr || [];
        var cfrNeedText = parsed.cfr_need_text || [];
        // U.S. Code sections, public laws and Statutes at Large pages go to
        // GovInfo as numbers only (title and section, Congress and law
        // number, volume and page).
        var gov = parsed.govinfo || [];
        var govNeedText = parsed.govinfo_need_text || [];
        var total = citations.length + cfr.length + gov.length;
        if (!total) { return null; }
        status(
          "Looking up " + total + " citation" + (total === 1 ? "" : "s") +
          (needText.length + cfrNeedText.length
            ? ", with full text for " + (needText.length + cfrNeedText.length) : "") + "\u2026",
          { progress: .93 }
        );
        var sent = citations.concat(cfr.map(function (c) { return c.cite; }))
          .concat(gov.map(govLabel));
        var answers;
        var first = citations.length || cfr.length
          ? lookupInBatches(url, citations, needText, needPages, cfr, cfrNeedText)
          : Promise.resolve({ results: null, statutes: null });
        return first
          .then(function (a) {
            answers = a;
            return lookupGovinfo(url, gov, govNeedText);
          })
          .then(function (govinfo) {
            answers.govinfo = govinfo;
            state.sentCitations = sent;
            return answers;
          });
      })
      .catch(function (err) {
        state.sentCitations = null;
        lookupWarning = lookupFailureMessage(err);
        lookupError = (err && err.message) ? err.message : String(err);
        return null;
      });
  }

  /* ---------------- status ---------------- */

  function status(msg, opts) {
    opts = opts || {};
    var box = el("status");
    box.hidden = false;
    box.className = "status" + (opts.error ? " err" : "");
    box.textContent = msg;
    if (typeof opts.progress === "number") {
      var t = document.createElement("div");
      t.className = "track";
      var i = document.createElement("i");
      i.style.width = Math.round(opts.progress * 100) + "%";
      t.appendChild(i);
      box.appendChild(t);
    }
  }
  function clearStatus() { el("status").hidden = true; }

  /* The memo under the drop zone. It sits where someone decides whether to
   * hand over a privileged draft, which is the only place the claim is worth
   * making. Set as markup rather than text so the first clause can carry
   * weight without a separate label. */
  function badge(stateName, html) {
    el("privacy-badge").setAttribute("data-state", stateName);
    el("privacy-badge-text").innerHTML = html;
  }

  /* ---------------- stored sample ---------------- */

  function loadStored() {
    if (state.stored) return Promise.resolve(state.stored);
    return fetch("sample.json")
      .then(function (r) { return r.json(); })
      .then(function (d) { state.stored = d; return d; });
  }

  /* ---------------- python ---------------- */

  function script(src) {
    return new Promise(function (res, rej) {
      var s = document.createElement("script");
      s.src = src;
      s.onload = res;
      s.onerror = function () { rej(new Error("could not load " + src)); };
      document.head.appendChild(s);
    });
  }

  function boot() {
    if (state.booting) return state.booting;
    state.booting = script(PY + "pyodide.js")
      .then(function () {
        status("Starting the checker. About 10 MB, once per visit.", { progress: .3 });
        return window.loadPyodide({ indexURL: PY });
      })
      .then(function (py) {
        status("Loading Law-Cite-Buster\u2026", { progress: .7 });
        // The site serves a real wheel, built in CI from this repo, so the
        // package is installed the ordinary way rather than written into
        // Pyodide's filesystem by hand.
        return py.loadPackage(["micropip", "pyyaml"])  // pyyaml: the vendored CiteURL reads its citation templates with it
          .then(function () {
            return py.runPythonAsync(
              "import micropip\n" +
              "await micropip.install('" + WHEEL + "')\n" +
              "import lawcitebuster.web as web\n" +
              "web.version()\n"
            );
          })
          .then(function (v) {
            state.py = py;
            state.live = true;
            el("version").textContent = "v" + v;
            return py;
          });
      })
      .catch(function (err) {
        state.booting = null;
        state.live = false;
        throw err;
      });
    return state.booting;
  }

  /* ---------------- reading files ---------------- */

  function readText(f) {
    return new Promise(function (res, rej) {
      var r = new FileReader();
      r.onload = function () { res(r.result); };
      r.onerror = function () { rej(new Error("could not read that file")); };
      r.readAsText(f);
    });
  }
  function readBuf(f) {
    return new Promise(function (res, rej) {
      var r = new FileReader();
      r.onload = function () { res(r.result); };
      r.onerror = function () { rej(new Error("could not read that file")); };
      r.readAsArrayBuffer(f);
    });
  }

  /* pdf.js 4.x ships only ES modules (pdf.min.mjs); the old UMD pdf.min.js
   * path does not exist, so it is loaded with import(). Its worker is
   * cross-origin, which pdf.js wraps in a blob: worker that CSP allows. */
  var PDFJS = "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.6.82/build/";
  var pdfjs = null;
  function loadPdf() {
    if (pdfjs) return pdfjs;
    pdfjs = import(PDFJS + "pdf.min.mjs").then(function (lib) {
      if (!lib || !lib.getDocument) throw new Error("pdf.js did not load");
      lib.GlobalWorkerOptions.workerSrc = PDFJS + "pdf.worker.min.mjs";
      return lib;
    }).catch(function (err) {
      pdfjs = null;
      throw new Error("the PDF reader did not load (" + (err.message || err) + ")");
    });
    return pdfjs;
  }

  /* Rebuild lines from positioned glyph runs: pdf.js yields layout order with
   * no newlines, and joining with spaces welds a case name onto the line
   * above, which costs citation recall. */
  function joinItems(items) {
    var out = [], lastY = null;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (typeof it.str !== "string") continue;
      var y = it.transform ? Math.round(it.transform[5]) : null;
      if (lastY !== null && y !== null && Math.abs(y - lastY) > 2) out.push("\n");
      out.push(it.str);
      if (it.hasEOL) out.push("\n");
      if (y !== null) lastY = y;
    }
    return out.join("").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n");
  }

  function pdfToText(buf) {
    return loadPdf()
      .then(function (lib) { return lib.getDocument({ data: new Uint8Array(buf) }).promise; })
      .then(function (pdf) {
        var pages = [], chain = Promise.resolve();
        for (var i = 1; i <= pdf.numPages; i++) {
          chain = chain.then(reader(pdf, i, pages));
        }
        return chain.then(function () { return pages.join("\n\n"); });
      });
  }
  function reader(pdf, n, sink) {
    return function () {
      status("Reading page " + n + " of " + pdf.numPages + "\u2026", { progress: n / pdf.numPages });
      return pdf.getPage(n).then(function (p) { return p.getTextContent(); })
        .then(function (c) { sink.push(joinItems(c.items)); });
    };
  }

  /* ---------------- running ---------------- */

  function handleFile(f) {
    if (!f) return;
    if (f.size > MAX) {
      status("That file is " + Math.round(f.size / 1048576) + " MB. The limit " +
             "here is 25 MB, since everything runs in this tab.", { error: true });
      return;
    }
    state.filename = f.name;
    el("results").hidden = true;
    status("Starting up\u2026", { progress: .1 });

    var lower = f.name.toLowerCase();
    // Only a failure to start the runtime may show the stored sample. Any
    // failure reading or checking the user's own file must say so and show
    // no results, or a stored report could pass for a check of their brief.
    boot().then(function () {
      var job;
      if (lower.endsWith(".pdf")) {
        job = readBuf(f).then(pdfToText).then(function (t) { return run(t, f.name, true); });
      } else if (lower.endsWith(".docx")) {
        job = readBuf(f).then(function (b) { return runDocx(b, f.name); });
      } else {
        job = readText(f).then(function (t) { return run(t, f.name, false); });
      }
      return job.catch(function (err) {
        state.report = null;
        el("results").hidden = true;
        status("Could not check " + f.name + ": " + (err.message || err) +
               ". Nothing below is from your file.", { error: true });
      });
    }, function (err) {
      fallback("Could not start the live checker (" + (err.message || err) + ").");
    });
  }

  function run(text, name, fromPdf) {
    if (!text || !text.replace(/\s/g, "")) {
      status(fromPdf
        ? "No text could be extracted from that PDF. It is almost certainly a " +
          "scan, which needs OCR first, and sending it away to be read " +
          "would defeat the point of this page."
        : "That file appears to be empty.", { error: true });
      return;
    }
    status("Checking " + text.length.toLocaleString() + " characters\u2026", { progress: .9 });
    lookupWarning = null;
    lookupError = null;
    var py = state.py;
    return maybeLookup(text).then(function (answers) {
      var req = JSON.stringify({
        text: text,
        name: name,
        corpus_json: state.corpusJson,
        lookups: answers && answers.results,
        statute_lookups: answers && answers.statutes,
        govinfo_lookups: answers && answers.govinfo,
        lookup_error: lookupError,
        // Only a comprehensive source may call a citation fake. An operator
        // pointing this at a partial corpus must say so in config.js, or a
        // missing case would be reported as invented.
        lookups_comprehensive: CONFIG.citationProxyComprehensive !== false,
        lookups_source: CONFIG.citationProxyLabel || "lookup service"
      });
      text = null;
      py.globals.set("_req", req);
      return py.runPythonAsync("web.analyze_json(_req)").then(function (raw) {
        py.globals.set("_req", null);
        finish(raw);
      });
    });
  }

  function runDocx(buf, name) {
    status("Reading the Word file\u2026", { progress: .8 });
    var py = state.py;
    py.globals.set("_b", new Uint8Array(buf));
    return py.runPythonAsync(
      "import json, os, tempfile\n" +
      "from lawcitebuster.extract import _docx_to_text\n" +
      "_p = os.path.join(tempfile.mkdtemp(), 'u.docx')\n" +
      "try:\n" +
      "    open(_p,'wb').write(bytes(_b.to_py()))\n" +
      "    _o = json.dumps({'text': _docx_to_text(_p)})\n" +
      "except Exception as e:\n" +
      "    _o = json.dumps({'error': f'{type(e).__name__}: {e}'})\n" +
      "finally:\n" +
      "    try: os.remove(_p)\n" +
      "    except OSError: pass\n" +
      "_o\n"
    ).then(function (raw) {
      py.globals.set("_b", null);
      var p = JSON.parse(raw);
      if (p.error) { status("That Word file could not be read: " + p.error, { error: true }); return; }
      return run(p.text, name, false);
    });
  }

  function finish(raw) {
    var rep;
    try { rep = JSON.parse(raw); }
    catch (e) { status("The checker returned something unreadable.", { error: true }); return; }
    if (rep.error) { status(rep.error, { error: true }); return; }
    state.report = rep;
    state.filter = "all";
    clearStatus();
    render(rep);
    el("results").hidden = false;
    el("results").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /* The page must stay explorable even where the runtime will not load. It
   * says so rather than letting a stored result pass for a live one. */
  function fallback(why) {
    loadStored().then(function (d) {
      state.report = d.report;
      state.filter = "all";
      render(d.report);
      el("results").hidden = false;
      status(why + " Showing the stored result for the sample brief so you " +
             "can still see the interface. These numbers are real output, " +
             "computed earlier, not a check of your file.", { error: true });
      el("results").scrollIntoView({ behavior: "smooth", block: "start" });
    }).catch(function () {
      status(why, { error: true });
    });
  }

  function runSample() {
    state.filename = "sample_brief.txt";
    el("results").hidden = true;
    status("Starting up\u2026", { progress: .1 });
    loadStored().then(function (d) {
      return boot()
        .then(function () { return run(d.text, "sample_brief.txt", false); })
        .catch(function (err) {
          fallback("Could not start the live checker (" + (err.message || err) + ").");
        });
    });
  }

  /* ---------------- rendering ---------------- */

  function render(rep) {
    el("verdict").setAttribute("data-v", rep.verdict);
    el("verdict-word").textContent = rep.verdict;
    el("verdict-doc").textContent =
      rep.document + "  |  " + (rep.stats.case_citations || 0) +
      " case citations, " + (rep.stats.quotations || 0) + " quotations";

    var t = el("tallies");
    t.textContent = "";
    [["fail", "Failed"], ["warn", "Warnings"], ["skip", "Unverified"],
     ["outside", "Not covered"], ["pass", "Passed"]]
      .filter(function (p) { return p[0] !== "outside" || rep.counts.outside; })
      .forEach(function (p) {
        var d = document.createElement("div");
        var dt = document.createElement("dt"); dt.textContent = p[1];
        var dd = document.createElement("dd");
        dd.textContent = rep.counts[p[0]] || 0;
        dd.className = "t-" + p[0];
        d.appendChild(dt); d.appendChild(dd); t.appendChild(d);
      });

    renderGap(rep);
    renderSent(rep);
    renderChips(rep);
    renderFindings(rep);
    renderMatrix(rep);
  }

  function renderGap(rep) {
    var box = el("unverified-notice");
    if (!rep.counts.skip && !rep.counts.outside && !lookupWarning) { box.hidden = true; return; }
    box.hidden = false;
    var missing = (rep.library_checks || []).filter(function (n) {
      return (rep.checks_not_run || []).indexOf(n) !== -1;
    });
    var parts = [];
    // A lookup that failed is the first thing to say: without it the reader
    // would read "these need a law library" as a configuration fact rather
    // than as something that broke on this run.
    if (lookupWarning) { parts.push(lookupWarning); }
    if (missing.length && !rep.has_library) {
      parts.push(rep.checks_run.length + " checks ran and are listed below: " +
        "reporter validity, series dates, courts, pincites, internal " +
        "consistency and cross-references. These catch fabricated and " +
        "garbled citations with no outside source at all.");
      parts.push("The remaining " + missing.length + " need a law library, " +
        "which this page cannot reach because nothing leaves your browser: " +
        "whether each case exists, whether quoted words appear in the " +
        "opinion, and whether an authority has been overruled. They are " +
        "marked unverified, never passed.");
    } else {
      if (rep.counts.skip) {
        parts.push(rep.counts.skip + " checks could not be completed. They are " +
          "marked unverified, which is not the same as passing.");
      }
      if (rep.counts.outside) {
        parts.push(rep.counts.outside + " are not covered: foreign law reports, " +
          "treaties, database numbers and similar sources that no US law " +
          "library this page uses holds. Check those by hand.");
      }
    }
    el("unverified-text").textContent = parts.join(" ");
  }

  function renderSent(rep) {
    var box = el("sent-notice");
    if (!state.sentCitations || !state.sentCitations.length) { box.hidden = true; return; }
    box.hidden = false;
    var host;
    try { host = new URL(proxyUrl()).host; } catch (e) { host = "the lookup service"; }
    el("sent-text").textContent =
      state.sentCitations.length + " citation strings were sent to " + host +
      " and checked against public law libraries (CourtListener, the " +
      "Caselaw Access Project, the eCFR and GovInfo, as each applies). " +
      "Your document was not sent, and neither was its date. " +
      "This is the complete list of what left this tab:";
    el("sent-list").textContent = state.sentCitations.join("\n");
  }

  function renderChips(rep) {
    var box = el("filters");
    box.textContent = "";
    [["all", "All"], ["fail", "Failed"], ["warn", "Warnings"],
     ["skip", "Unverified"], ["outside", "Not covered"], ["pass", "Passed"]].forEach(function (p) {
      var key = p[0];
      var n = key === "all"
        ? rep.findings.filter(function (f) { return f.outcome !== "pass"; }).length
        : rep.counts[key];
      if (key !== "all" && !n) return;
      var b = document.createElement("button");
      b.type = "button";
      b.className = "chip-btn";
      b.textContent = p[1] + " " + n;
      b.setAttribute("aria-pressed", String(state.filter === key));
      b.addEventListener("click", function () {
        state.filter = key;
        renderChips(rep);
        renderFindings(rep);
      });
      box.appendChild(b);
    });
  }

  function renderFindings(rep) {
    var list = el("findings");
    list.textContent = "";
    var items = rep.findings.filter(function (f) {
      if (state.filter === "pass") return f.outcome === "pass";
      if (f.outcome === "pass") return false;
      if (state.filter === "outside") return f.coverage === "outside";
      if (state.filter === "skip") return f.outcome === "skip" && f.coverage !== "outside";
      return state.filter === "all" || f.outcome === state.filter;
    });

    el("findings-heading").textContent =
      state.filter === "pass" ? "Checks passed" : "Problems found";
    var empty = el("findings-empty");
    empty.textContent = state.filter === "pass"
      ? "No checks passed."
      : "Nothing failed. Note the unverified items above before relying on this.";
    empty.hidden = items.length > 0;
    if (!items.length) return;

    items.forEach(function (f) {
      var li = document.createElement("li");

      var mark = document.createElement("div");
      mark.className = "f-mark " + f.outcome;
      mark.textContent = f.coverage === "outside"
        ? "\u2013 NOT COVERED"
        : GLYPH[f.outcome] + " " + LABEL[f.outcome];
      var ck = document.createElement("span");
      ck.className = "f-check";
      ck.textContent = f.check;
      mark.appendChild(ck);
      if (f.line) {
        var ln = document.createElement("span");
        ln.className = "f-check";
        ln.textContent = "line " + f.line;
        mark.appendChild(ln);
      }
      li.appendChild(mark);

      var body = document.createElement("div");
      var subj = document.createElement("p");
      subj.className = "f-subject";
      subj.textContent = f.subject === "<document>" ? "Whole document" : f.subject;
      body.appendChild(subj);
      var msg = document.createElement("p");
      msg.className = "f-msg";
      msg.textContent = f.message;
      body.appendChild(msg);
      if (f.suggestion) {
        var fix = document.createElement("p");
        fix.className = "f-fix";
        fix.textContent = f.suggestion;
        body.appendChild(fix);
      }
      li.appendChild(body);
      list.appendChild(li);
    });
  }

  function renderMatrix(rep) {
    var table = el("matrix");
    table.textContent = "";
    el("legend").textContent = "";
    if (!rep.subjects.length || !rep.columns.length) return;

    var thead = document.createElement("thead");
    var hr = document.createElement("tr");
    hr.appendChild(document.createElement("th"));
    rep.columns.forEach(function (c) {
      var th = document.createElement("th");
      th.scope = "col";
      th.textContent = c.abbrev;
      th.title = c.check;
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    table.appendChild(thead);

    var tb = document.createElement("tbody");
    rep.subjects.forEach(function (row) {
      var tr = document.createElement("tr");
      tr.setAttribute("data-v", row.verdict);
      var th = document.createElement("th");
      th.scope = "row"; th.className = "rl";
      th.textContent = row.subject; th.title = row.subject;
      tr.appendChild(th);
      rep.columns.forEach(function (c) {
        var td = document.createElement("td");
        var o = row.cells[c.check];
        td.className = o ? "c-" + o : "c-na";
        td.textContent = o ? GLYPH[o] : "\u00b7";
        if (o) td.title = c.check + ": " + LABEL[o];
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    table.appendChild(tb);

    var lg = el("legend");
    rep.columns.forEach(function (c) {
      var li = document.createElement("li");
      var code = document.createElement("code");
      code.textContent = c.abbrev;
      li.appendChild(code);
      li.appendChild(document.createTextNode(" " + c.check));
      lg.appendChild(li);
    });
  }

  /* ---------------- catalogue ---------------- */

  function showCatalogue() {
    var box = el("catalogue");
    if (!box.hidden) { box.hidden = true; return; }
    var source = state.py
      ? state.py.runPythonAsync("import json; json.dumps(web.check_catalogue())")
          .then(JSON.parse)
      : loadStored().then(function (d) { return d.catalogue; });

    source.then(function (checks) {
      var table = document.createElement("table");
      var thead = document.createElement("thead");
      var hr = document.createElement("tr");
      ["Check", "What it catches", "Runs here"].forEach(function (h) {
        var th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      table.appendChild(thead);
      var tb = document.createElement("tbody");
      checks.forEach(function (c) {
        var tr = document.createElement("tr");
        var a = document.createElement("td");
        var code = document.createElement("code");
        code.textContent = c.name;
        a.appendChild(code); tr.appendChild(a);
        var b = document.createElement("td");
        b.textContent = c.description; tr.appendChild(b);
        var d = document.createElement("td");
        var tag = document.createElement("span");
        tag.className = "tag" + (c.needs_library ? "" : " here");
        tag.textContent = c.needs_library ? "needs a library" : "yes";
        d.appendChild(tag); tr.appendChild(d);
        tb.appendChild(tr);
      });
      table.appendChild(tb);
      box.textContent = "";
      box.appendChild(table);
      box.hidden = false;
    });
  }

  /* ---------------- downloads ---------------- */

  function download(name, text, mime) {
    var blob = new Blob([text], { type: mime });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url; a.download = name;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }
  function base() { return (state.filename || "report").replace(/\.[^.]+$/, ""); }

  function toMarkdown(rep) {
    var out = [
      "# Law-Cite-Buster report: " + rep.document, "",
      "**Verdict: " + rep.verdict + "**: " + rep.counts.fail + " failed, " +
        rep.counts.warn + " warnings, " + rep.counts.skip + " unverified, " +
        (rep.counts.outside ? rep.counts.outside + " not covered, " : "") +
        rep.counts.pass + " passed.", ""
    ];
    if (!rep.has_library) {
      out.push("> Run in a browser with no law library. Citation existence, " +
               "quotation accuracy and subsequent treatment were **not** checked.", "");
    }
    [["fail", "Failures"], ["warn", "Warnings"], ["skip", "Unverified"]].forEach(function (p) {
      var g = rep.findings.filter(function (f) { return f.outcome === p[0]; });
      if (!g.length) return;
      out.push("## " + p[1] + " (" + g.length + ")", "");
      g.forEach(function (f) {
        out.push("- **" + f.subject + "**" + (f.line ? " (line " + f.line + ")" : "") +
                 ": " + f.message);
        if (f.suggestion) out.push("  - " + f.suggestion);
      });
      out.push("");
    });
    out.push("---", "", "Mechanical checks only. Not a citator, and no " +
             "indication of whether an authority supports the proposition it " +
             "is cited for.");
    return out.join("\n");
  }

  function shred() {
    state.report = null; state.filename = null;
    state.filter = "all"; state.sentCitations = null;
    lookupWarning = null;
    el("file").value = "";
    el("results").hidden = true;
    ["findings", "matrix", "legend", "tallies", "filters", "sent-list"]
      .forEach(function (id) { el(id).textContent = ""; });
    el("sent-notice").hidden = true;
    el("verdict-word").textContent = "";
    el("verdict-doc").textContent = "";
    if (state.py) {
      state.py.runPythonAsync(
        "import gc\n" +
        "for _n in ('_req','_b','_o'): globals().pop(_n, None)\n" +
        "gc.collect()\n"
      ).catch(function () {});
    }
    status("Cleared. Nothing was ever uploaded; close the tab to discard the " +
           "runtime as well.");
    setTimeout(clearStatus, 6000);
  }

  /* ---------------- tabs ---------------- */

  function initTabs() {
    var tabs = [].slice.call(document.querySelectorAll('[role="tab"]'));

    // Nothing is open on load: the page should start on the drop zone, not on
    // a wall of explanation. `tab` of null closes everything.
    function select(tab) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", String(on));
        el(t.getAttribute("aria-controls")).hidden = !on;
      });
      // Keep one tab reachable by keyboard even when every panel is closed.
      var focusable = tab || tabs[0];
      tabs.forEach(function (t) { t.tabIndex = t === focusable ? 0 : -1; });
    }

    tabs.forEach(function (t, i) {
      t.addEventListener("click", function () {
        var open = t.getAttribute("aria-selected") === "true";
        select(open ? null : t);
      });
      t.addEventListener("keydown", function (e) {
        var d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (!d) return;
        e.preventDefault();
        var next = tabs[(i + d + tabs.length) % tabs.length];
        select(next);
        next.focus();
      });
    });
    select(null);

    el("go-word").addEventListener("click", function () {
      select(el("tab-word"));
      el("tab-word").scrollIntoView({ behavior: "smooth", block: "center" });
      el("tab-word").focus();
    });
  }

  /* ---------------- options ---------------- */

  var CORPUS_SAMPLE = JSON.stringify([{
    cite: "410 U.S. 113",
    parallel_cites: ["93 S. Ct. 705"],
    case_name: "Roe v. Wade",
    court: "Supreme Court of the United States",
    date_filed: "1973-01-22",
    first_page: 113, last_page: 178,
    tracks_treatment: true,
    treatment: ["overruled by Dobbs v. Jackson Women's Health Org."],
    text_is_complete: true,
    text: "the full opinion text, so quotations can be checked"
  }], null, 2);

  function initOptions() {
    var url = proxyUrl();
    if (url) {
      var host;
      try { host = new URL(url).host; } catch (e) { host = url; }
      el("opt-lookup-note").textContent =
        "Every case is looked up in public law libraries. Only the citation " +
        "numbers, such as “410 U.S. 113”, are sent; your document never " +
        "is, and the results list exactly what was.";
      el("opt-lookup-note").title = "Through " + host;
    } else {
      el("opt-lookup-note").textContent =
        "No lookup service is wired into this page, so it cannot ask a " +
        "library whether a case exists. Load your own authority list below " +
        "and those checks run here, with no network access at all.";
    }

    el("corpus-format").addEventListener("click", function () {
      var box = el("corpus-sample");
      box.hidden = !box.hidden;
      if (!box.hidden) box.textContent = CORPUS_SAMPLE;
    });

    el("corpus-file").addEventListener("change", function () {
      var f = el("corpus-file").files[0];
      if (!f) return;
      readText(f).then(function (t) {
        try {
          var parsed = JSON.parse(t);
          var n = Array.isArray(parsed) ? parsed.length
            : (parsed.authorities || parsed.cases || parsed.records || []).length;
          state.corpusJson = t;
          el("corpus-clear").hidden = false;
          corpusStatus("Loaded " + f.name + " with " + n + " records. Citation " +
            "existence, quotations and amendments will now be checked against " +
            "it, with no network access. A citation missing from your list is " +
            "reported unverified rather than invented, unless the list " +
            "declares itself comprehensive.", false);
        } catch (e) {
          state.corpusJson = null;
          corpusStatus("That file is not valid JSON: " + e.message, true);
        }
      });
    });

    el("corpus-clear").addEventListener("click", function () {
      state.corpusJson = null;
      el("corpus-file").value = "";
      el("corpus-clear").hidden = true;
      el("corpus-status").hidden = true;
    });
  }

  function corpusStatus(msg, isErr) {
    var box = el("corpus-status");
    box.hidden = false;
    box.textContent = msg;
    box.className = "opt-status" + (isErr ? " err" : "");
  }

  /* ---------------- wiring ---------------- */

  function init() {
    var drop = el("drop"), input = el("file");
    el("browse").addEventListener("click", function (e) { e.stopPropagation(); input.click(); });
    drop.addEventListener("click", function () { input.click(); });
    drop.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
    });
    input.addEventListener("change", function () { handleFile(input.files[0]); });

    ["dragenter", "dragover"].forEach(function (t) {
      drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add("over"); });
    });
    ["dragleave", "drop"].forEach(function (t) {
      drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.remove("over"); });
    });
    drop.addEventListener("drop", function (e) {
      if (e.dataTransfer && e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
    });

    el("try-sample").addEventListener("click", function (e) { e.stopPropagation(); runSample(); });
    el("download-json").addEventListener("click", function () {
      if (state.report) download(base() + "-lawcitebuster.json", JSON.stringify(state.report, null, 2), "application/json");
    });
    el("download-md").addEventListener("click", function () {
      if (state.report) download(base() + "-lawcitebuster.md", toMarkdown(state.report), "text/markdown");
    });
    el("shred").addEventListener("click", shred);
    el("show-catalogue").addEventListener("click", showCatalogue);

    initTabs();
    initOptions();

    if (location.protocol === "https:" || location.hostname === "localhost") {
      badge("ok",
        "<b>We do not save or retain any information.</b> Your file is read " +
        "in this browser tab and never uploaded, so there is nothing for us " +
        "to store, log or hand over.");
    } else {
      badge("warn",
        "This page is not served over HTTPS, so the code reaching you could " +
        "have been altered in transit. Nothing is uploaded either way, but " +
        "use an HTTPS address for a real document.");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else { init(); }
})();

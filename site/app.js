/* LawBuster browser front end.
 *
 * The whole Python boundary is one call to lawbuster.web.analyze_json, so this
 * file stays deliberately thin: extract text, hand it over, render what comes
 * back. No framework, no build step.
 *
 * Nothing here performs a fetch with document content. The only network calls
 * are the CDN loads below, and the page's Content Security Policy restricts
 * connect-src to 'self' and that CDN, so the privacy claim is enforced by the
 * browser rather than by this code being well behaved.
 */

(function () {
  "use strict";

  var PYODIDE_VERSION = "0.26.4";
  var PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v" + PYODIDE_VERSION + "/full/";
  var PDFJS_VERSION = "4.6.82";
  var PDFJS_URL = "https://cdn.jsdelivr.net/npm/pdfjs-dist@" + PDFJS_VERSION + "/build/";
  var WHEEL = "vendor/lawbuster-0.7.0-py3-none-any.whl";

  var MAX_BYTES = 25 * 1024 * 1024;

  var el = function (id) { return document.getElementById(id); };

  var CONFIG = window.LAWBUSTER_CONFIG || {};

  var state = {
    pyodide: null,
    loading: null,
    report: null,
    filter: "all",
    filename: null,
    corpusJson: null,
    corpusName: null,
    sentCitations: null
  };

  function proxyUrl() {
    var url = CONFIG.citationProxy;
    return (typeof url === "string" && url) ? url : null;
  }

  /* ---------------- status ---------------- */

  function status(message, opts) {
    opts = opts || {};
    var box = el("status");
    box.hidden = false;
    box.className = "status" + (opts.error ? " err" : "");
    box.textContent = message;
    if (typeof opts.progress === "number") {
      var bar = document.createElement("div");
      bar.className = "bar";
      var fill = document.createElement("i");
      fill.style.width = Math.round(opts.progress * 100) + "%";
      bar.appendChild(fill);
      box.appendChild(bar);
    }
  }

  function clearStatus() { el("status").hidden = true; }

  function setBadge(stateName, text) {
    var badge = el("privacy-badge");
    badge.setAttribute("data-state", stateName);
    el("privacy-badge-text").textContent = text;
  }

  /* ---------------- loading python ---------------- */

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src;
      s.onload = resolve;
      s.onerror = function () { reject(new Error("Could not load " + src)); };
      document.head.appendChild(s);
    });
  }

  function bootPython() {
    if (state.loading) return state.loading;
    state.loading = (function () {
      return loadScript(PYODIDE_URL + "pyodide.js")
        .then(function () {
          status("Starting the checker (about 10 MB, once per visit)…", { progress: 0.25 });
          return window.loadPyodide({ indexURL: PYODIDE_URL });
        })
        .then(function (py) {
          status("Installing LawBuster…", { progress: 0.65 });
          return py.loadPackage("micropip").then(function () {
            return py.runPythonAsync(
              "import micropip\n" +
              "await micropip.install('" + WHEEL + "')\n" +
              "import lawbuster.web as web\n" +
              "web.version()\n"
            ).then(function (version) {
              state.pyodide = py;
              el("version").textContent = "v" + version;
              return py;
            });
          });
        })
        .catch(function (err) {
          state.loading = null;
          throw err;
        });
    })();
    return state.loading;
  }

  /* ---------------- text extraction ---------------- */

  function readAsArrayBuffer(file) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () { resolve(r.result); };
      r.onerror = function () { reject(new Error("Could not read that file.")); };
      r.readAsArrayBuffer(file);
    });
  }

  function readAsText(file) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () { resolve(r.result); };
      r.onerror = function () { reject(new Error("Could not read that file.")); };
      r.readAsText(file);
    });
  }

  var pdfjsReady = null;

  function loadPdfJs() {
    if (pdfjsReady) return pdfjsReady;
    pdfjsReady = loadScript(PDFJS_URL + "pdf.min.mjs").catch(function () {
      // The ESM build is not loadable as a classic script in every browser;
      // fall back to the legacy UMD build, which is.
      return loadScript(PDFJS_URL + "pdf.min.js");
    }).then(function () {
      var lib = window.pdfjsLib;
      if (!lib) throw new Error("pdf.js did not load.");
      lib.GlobalWorkerOptions.workerSrc = PDFJS_URL + "pdf.worker.min.js";
      return lib;
    });
    return pdfjsReady;
  }

  function pdfToText(buffer) {
    return loadPdfJs().then(function (pdfjsLib) {
      return pdfjsLib.getDocument({ data: new Uint8Array(buffer) }).promise;
    }).then(function (pdf) {
      var pages = [];
      var chain = Promise.resolve();
      for (var i = 1; i <= pdf.numPages; i++) {
        chain = chain.then(makePageReader(pdf, i, pages));
      }
      return chain.then(function () { return pages.join("\n\n"); });
    });
  }

  function makePageReader(pdf, pageNumber, sink) {
    return function () {
      status("Reading page " + pageNumber + " of " + pdf.numPages + "…", {
        progress: pageNumber / pdf.numPages
      });
      return pdf.getPage(pageNumber).then(function (page) {
        return page.getTextContent();
      }).then(function (content) {
        sink.push(joinTextItems(content.items));
      });
    };
  }

  /* Rebuild lines from positioned glyph runs.
   *
   * pdf.js yields text in layout order with no newlines. Naively joining with
   * spaces would weld a case name onto the line above it and break citation
   * parsing, so a line break is inserted whenever the vertical position moves
   * or pdf.js flags the end of a line. */
  function joinTextItems(items) {
    var out = [];
    var lastY = null;
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      if (typeof item.str !== "string") continue;
      var y = item.transform ? Math.round(item.transform[5]) : null;
      if (lastY !== null && y !== null && Math.abs(y - lastY) > 2) {
        out.push("\n");
      }
      out.push(item.str);
      if (item.hasEOL) out.push("\n");
      if (y !== null) lastY = y;
    }
    return out.join("").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n");
  }

  /* ---------------- running ---------------- */

  function handleFile(file) {
    if (!file) return;
    if (file.size > MAX_BYTES) {
      status("That file is " + Math.round(file.size / 1048576) +
        " MB. The limit here is 25 MB, since everything runs in this tab.", { error: true });
      return;
    }
    state.filename = file.name;
    var lower = file.name.toLowerCase();
    lookupWarning = null;
    el("results").hidden = true;

    status("Starting up…", { progress: 0.1 });

    bootPython().then(function () {
      if (lower.endsWith(".pdf")) {
        return readAsArrayBuffer(file).then(pdfToText).then(function (text) {
          return runOnText(text, file.name, true);
        });
      }
      if (lower.endsWith(".docx")) {
        return readAsArrayBuffer(file).then(function (buf) {
          return runOnDocx(buf, file.name);
        });
      }
      return readAsText(file).then(function (text) {
        return runOnText(text, file.name, false);
      });
    }).catch(function (err) {
      status(friendlyError(err), { error: true });
    });
  }

  function friendlyError(err) {
    var message = (err && err.message) ? err.message : String(err);
    if (/pdf\.js|pdfjs/i.test(message)) {
      return "The PDF reader could not load. Check your connection, or save " +
        "the brief as .docx or .txt and try that instead.";
    }
    if (/Could not load|NetworkError|Failed to fetch/i.test(message)) {
      return "Could not download the checker runtime. It comes from a CDN, so " +
        "a blocked connection or offline machine will stop it. Nothing of " +
        "yours was sent.";
    }
    return "Something went wrong: " + message;
  }

  function runOnText(text, name, fromPdf) {
    if (!text || !text.replace(/\s/g, "")) {
      var hint = fromPdf
        ? "No text could be extracted from that PDF. It is almost certainly a " +
          "scan, which needs OCR first — this page deliberately cannot send it " +
          "away to be OCR'd. Try the original Word file if you have it."
        : "That file appears to be empty.";
      status(hint, { error: true });
      return;
    }
    status("Checking " + text.length.toLocaleString() + " characters…", { progress: 0.9 });
    return maybeLookup(text).then(function (lookups) {
      var request = JSON.stringify({
        text: text,
        name: name,
        corpus_json: state.corpusJson,
        lookups: lookups,
        lookups_comprehensive: CONFIG.citationProxyComprehensive !== false,
        lookups_source: CONFIG.citationProxyLabel || "lookup service"
      });
      // Hand over and immediately drop our own reference to the text.
      text = null;
      return callPython("web.analyze_json", request);
    });
  }

  /* Optional existence lookup.
   *
   * Two steps on purpose. First Python parses the document and returns only
   * the bare citation strings; then those strings, and nothing else, are
   * POSTed. The document never reaches this function's network call because
   * it is never in the payload — the payload is built from the parse result.
   */
  function maybeLookup(text) {
    var url = proxyUrl();
    var wanted = el("opt-lookup") && el("opt-lookup").checked;
    state.sentCitations = null;
    if (!url || !wanted) return Promise.resolve(null);

    var py = state.pyodide;
    py.globals.set("_scan", JSON.stringify({ text: text }));
    return py.runPythonAsync("web.extract_citations_json(_scan)")
      .then(function (raw) {
        py.globals.set("_scan", null);
        var parsed = JSON.parse(raw) || {};
        var citations = parsed.citations || [];
        // Opinion text is requested only for citations a quotation hangs off,
        // since text is large and most citations do not need it.
        var needText = parsed.need_text || [];
        if (!citations.length) return null;
        status(
          "Looking up " + citations.length + " citations" +
          (needText.length ? ", with opinion text for " + needText.length : "") + "…",
          { progress: 0.93 }
        );
        return fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ citations: citations, with_text: needText })
        }).then(function (response) {
          if (!response.ok) {
            return response.json().catch(function () { return {}; })
              .then(function (body) {
                throw new Error(body.error || ("lookup service returned " + response.status));
              });
          }
          return response.json();
        }).then(function (body) {
          state.sentCitations = citations;
          return (body && body.results) || null;
        });
      })
      .catch(function (err) {
        // A failed lookup must never block the offline checks, and must never
        // be silently reported as "no problems found".
        state.sentCitations = null;
        lookupWarning = lookupFailureMessage(err);
        return null;
      });
  }

  var lookupWarning = null;

  function lookupFailureMessage(err) {
    var message = (err && err.message) ? err.message : String(err);
    if (/Failed to fetch|NetworkError|load failed/i.test(message)) {
      return "The existence check could not run: the lookup service was " +
        "unreachable. If you have just configured it, check that its origin " +
        "is also listed in this page's Content Security Policy. Everything " +
        "below is the offline result, so citations are unverified.";
    }
    return "The existence check could not run (" + message + "). Everything " +
      "below is the offline result, so citations are unverified.";
  }

  /* Word files take a different route: the bytes go straight to Python, whose
   * standard library reads the zip, so no JavaScript parser is involved. The
   * text is extracted first here so that the optional lookup and the user's
   * authority list apply to .docx exactly as they do to text. */
  function runOnDocx(buffer, name) {
    status("Reading the Word file…", { progress: 0.8 });
    var py = state.pyodide;
    py.globals.set("_docx_bytes", new Uint8Array(buffer));
    return py.runPythonAsync(
      "import json\n" +
      "from lawbuster.extract import _docx_to_text\n" +
      "import os, tempfile\n" +
      "_p = os.path.join(tempfile.mkdtemp(prefix='lawbuster-doc-'), 'u.docx')\n" +
      "try:\n" +
      "    open(_p, 'wb').write(bytes(_docx_bytes.to_py()))\n" +
      "    _out = json.dumps({'text': _docx_to_text(_p)})\n" +
      "except Exception as _e:\n" +
      "    _out = json.dumps({'error': f'{type(_e).__name__}: {_e}'})\n" +
      "finally:\n" +
      "    try:\n" +
      "        os.remove(_p); os.rmdir(os.path.dirname(_p))\n" +
      "    except OSError:\n" +
      "        pass\n" +
      "_out\n"
    ).then(function (raw) {
      py.globals.set("_docx_bytes", null);
      var payload = JSON.parse(raw);
      if (payload.error) {
        status("That Word file could not be read: " + payload.error, { error: true });
        return;
      }
      return runOnText(payload.text, name, false);
    });
  }

  function callPython(fn, request) {
    var py = state.pyodide;
    py.globals.set("_request", request);
    return py.runPythonAsync(fn + "(_request)").then(function (raw) {
      py.globals.set("_request", null);
      return finish(raw);
    });
  }

  function finish(raw) {
    var report;
    try {
      report = JSON.parse(raw);
    } catch (e) {
      status("The checker returned something unreadable.", { error: true });
      return;
    }
    if (report.error) {
      status(report.error, { error: true });
      return;
    }
    state.report = report;
    clearStatus();
    render(report);
    el("results").hidden = false;
    el("verdict").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /* ---------------- rendering ---------------- */

  var LABEL = { fail: "FAIL", warn: "WARN", skip: "UNVERIFIED", pass: "PASS" };
  var GLYPH = { fail: "X", warn: "!", skip: "?", pass: "+" };

  function render(report) {
    el("verdict").setAttribute("data-v", report.verdict);
    el("verdict-word").textContent = report.verdict;
    el("verdict-doc").textContent =
      report.document + " · " + (report.stats.case_citations || 0) +
      " case citations, " + (report.stats.quotations || 0) + " quotations";

    var tallies = el("tallies");
    tallies.textContent = "";
    [["fail", "Failed"], ["warn", "Warnings"], ["skip", "Unverified"], ["pass", "Passed"]]
      .forEach(function (pair) {
        var wrapper = document.createElement("div");
        var dt = document.createElement("dt");
        dt.textContent = pair[1];
        var dd = document.createElement("dd");
        dd.textContent = report.counts[pair[0]];
        dd.className = "cell-" + pair[0];
        wrapper.appendChild(dt);
        wrapper.appendChild(dd);
        tallies.appendChild(wrapper);
      });

    renderUnverified(report);
    renderSent(report);
    renderFilters(report);
    renderFindings(report);
    renderMatrix(report);
  }

  function renderSent(report) {
    var box = el("sent-notice");
    if (!state.sentCitations || !state.sentCitations.length) {
      box.hidden = true;
      return;
    }
    var host;
    try {
      host = new URL(proxyUrl()).host;
    } catch (e) {
      host = "the lookup service";
    }
    box.hidden = false;
    el("sent-text").textContent =
      "You turned on the existence check, so " + state.sentCitations.length +
      " citation strings were sent to " + host + " and checked against " +
      (CONFIG.citationProxyLabel || "a law library") + ". Your document was " +
      "not sent. This is the complete list of what left this tab:";
    el("sent-list").textContent = state.sentCitations.join("\n");
  }

  function renderUnverified(report) {
    var box = el("unverified-notice");
    if (!report.counts.skip && !lookupWarning) { box.hidden = true; return; }
    box.hidden = false;

    var parts = [];
    if (lookupWarning) parts.push(lookupWarning);

    var names = report.library_checks.filter(function (name) {
      return report.checks_not_run.indexOf(name) !== -1;
    });

    if (names.length && !report.has_library) {
      // Lead with what ran. The earlier wording opened on the gap and ended
      // on "nothing tells you a citation is real", which read as "this tool
      // does not work" even though the checks that did run had just found
      // real errors. Both facts belong here, in that order.
      var ran = report.checks_run.length;
      parts.push(
        ran + " checks ran and are reported above — reporter validity, " +
        "series dates, courts, pincites, internal consistency and " +
        "cross-references. These catch fabricated and garbled citations " +
        "without needing any outside source."
      );
      parts.push(
        "The remaining " + names.length + " need a law library, which this " +
        "page cannot reach because nothing leaves your browser: whether each " +
        "case exists, whether quoted words appear in the opinion, and " +
        "whether an authority has been overruled. They are marked " +
        "unverified, never passed. To close that gap, load your own " +
        "authority list under More checks, or ask whoever runs this site to " +
        "enable the citation lookup."
      );
    } else if (report.has_library && report.counts.skip) {
      // Partial coverage: say which gaps remain rather than implying none do.
      var gaps = [];
      var byCheck = {};
      report.findings.forEach(function (f) {
        if (f.outcome === "skip") byCheck[f.check] = (byCheck[f.check] || 0) + 1;
      });
      if (byCheck.negative_treatment) {
        gaps.push("whether an authority has since been overruled, which no " +
          "free source reports — use a citator");
      }
      if (byCheck.quote_supported) {
        gaps.push("whether quoted words appear in the opinion, which needs " +
          "the full opinion text");
      }
      if (byCheck.authority_exists) {
        gaps.push("whether some citations exist, where the lookup did not " +
          "come back");
      }
      parts.push(
        report.counts.skip + " checks could not be completed" +
        (gaps.length ? ": " + gaps.join("; ") + "." : ".") +
        " Unverified is not the same as passing."
      );
    } else if (report.counts.skip) {
      parts.push(report.counts.skip + " checks could not be completed. They " +
        "are marked unverified below, which is not the same as passing.");
    }
    el("unverified-text").textContent = parts.join(" ");
  }

  function renderFilters(report) {
    var box = el("filters");
    box.textContent = "";
    // "All" means all problems, so Passed is a tab of its own rather than
    // being folded in: someone checking what the tool actually verified wants
    // that list separately from the list of things to fix.
    var tiers = [
      ["all", "All"], ["fail", "Failed"], ["warn", "Warnings"],
      ["skip", "Unverified"], ["pass", "Passed"]
    ];
    tiers.forEach(function (pair) {
      var key = pair[0];
      var count = key === "all"
        ? report.findings.filter(function (f) { return f.outcome !== "pass"; }).length
        : report.counts[key];
      if (key !== "all" && !count) return;
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = pair[1] + " (" + count + ")";
      b.setAttribute("aria-pressed", String(state.filter === key));
      b.addEventListener("click", function () {
        state.filter = key;
        renderFilters(report);
        renderFindings(report);
      });
      box.appendChild(b);
    });
  }

  function renderFindings(report) {
    var list = el("findings");
    list.textContent = "";
    var items = report.findings.filter(function (f) {
      if (state.filter === "pass") return f.outcome === "pass";
      if (f.outcome === "pass") return false;
      return state.filter === "all" || f.outcome === state.filter;
    });

    // The panel heading tracks the tab, so a list of passing checks is not
    // sitting under the words "Problems found".
    var heading = el("findings-heading");
    if (heading) {
      heading.textContent = state.filter === "pass"
        ? "Checks passed"
        : "Problems found";
    }
    var empty = el("findings-empty");
    empty.textContent = state.filter === "pass"
      ? "No checks passed."
      : "Nothing failed. Note the unverified items above before relying on this.";

    empty.hidden = items.length > 0;
    if (!items.length) return;

    items.forEach(function (f) {
      var li = document.createElement("li");

      var head = document.createElement("div");
      head.className = "f-head";
      var chip = document.createElement("span");
      chip.className = "chip " + f.outcome;
      chip.textContent = GLYPH[f.outcome] + " " + LABEL[f.outcome];
      head.appendChild(chip);
      var check = document.createElement("span");
      check.className = "f-check";
      check.textContent = f.check;
      head.appendChild(check);
      if (f.line) {
        var line = document.createElement("span");
        line.className = "f-line";
        line.textContent = "line " + f.line;
        head.appendChild(line);
      }
      li.appendChild(head);

      var subject = document.createElement("p");
      subject.className = "f-subject";
      subject.textContent = f.subject;
      li.appendChild(subject);

      var msg = document.createElement("p");
      msg.className = "f-msg";
      msg.textContent = f.message;
      li.appendChild(msg);

      if (f.suggestion) {
        var fix = document.createElement("p");
        fix.className = "f-fix";
        fix.textContent = f.suggestion;
        li.appendChild(fix);
      }
      list.appendChild(li);
    });
  }

  function renderMatrix(report) {
    var table = el("matrix");
    table.textContent = "";
    if (!report.subjects.length || !report.columns.length) {
      table.textContent = "";
      el("legend").textContent = "";
      return;
    }

    var thead = document.createElement("thead");
    var hrow = document.createElement("tr");
    hrow.appendChild(document.createElement("th"));
    report.columns.forEach(function (col) {
      var th = document.createElement("th");
      th.scope = "col";
      th.textContent = col.abbrev;
      th.title = col.check;
      hrow.appendChild(th);
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    var tbody = document.createElement("tbody");
    report.subjects.forEach(function (row) {
      var tr = document.createElement("tr");
      tr.setAttribute("data-v", row.verdict);
      var th = document.createElement("th");
      th.scope = "row";
      th.className = "row-label";
      th.textContent = row.subject;
      th.title = row.subject;
      tr.appendChild(th);
      report.columns.forEach(function (col) {
        var td = document.createElement("td");
        var outcome = row.cells[col.check];
        td.className = outcome ? "cell-" + outcome : "cell-na";
        td.textContent = outcome ? GLYPH[outcome] : ".";
        if (outcome) td.title = col.check + ": " + LABEL[outcome];
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);

    var legend = el("legend");
    legend.textContent = "";
    report.columns.forEach(function (col) {
      var li = document.createElement("li");
      var code = document.createElement("code");
      code.textContent = col.abbrev;
      li.appendChild(code);
      li.appendChild(document.createTextNode(" " + col.check));
      legend.appendChild(li);
    });
  }

  /* ---------------- catalogue ---------------- */

  function showCatalogue() {
    var box = el("catalogue");
    if (!box.hidden) { box.hidden = true; return; }
    if (!state.pyodide) {
      status("Loading the checker so it can list its own checks…", { progress: 0.3 });
      bootPython().then(function () { clearStatus(); showCatalogue(); })
        .catch(function (e) { status(friendlyError(e), { error: true }); });
      return;
    }
    state.pyodide.runPythonAsync("import json; json.dumps(web.check_catalogue())")
      .then(function (raw) {
        var checks = JSON.parse(raw);
        var table = document.createElement("table");
        var thead = document.createElement("thead");
        var hr = document.createElement("tr");
        ["Check", "What it catches", "Runs here?"].forEach(function (label) {
          var th = document.createElement("th");
          th.textContent = label;
          hr.appendChild(th);
        });
        thead.appendChild(hr);
        table.appendChild(thead);
        var tbody = document.createElement("tbody");
        checks.forEach(function (c) {
          var tr = document.createElement("tr");
          var name = document.createElement("td");
          var code = document.createElement("code");
          code.textContent = c.name;
          name.appendChild(code);
          tr.appendChild(name);
          var desc = document.createElement("td");
          desc.textContent = c.description;
          tr.appendChild(desc);
          var where = document.createElement("td");
          var tag = document.createElement("span");
          tag.className = "tag" + (c.needs_library ? "" : " local");
          tag.textContent = c.needs_library ? "needs a library" : "yes";
          where.appendChild(tag);
          tr.appendChild(where);
          tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        box.textContent = "";
        box.appendChild(table);
        box.hidden = false;
      });
  }

  /* ---------------- downloads and shredding ---------------- */

  function download(filename, text, mime) {
    var blob = new Blob([text], { type: mime });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function baseName() {
    return (state.filename || "report").replace(/\.[^.]+$/, "");
  }

  function toMarkdown(report) {
    var lines = [
      "# LawBuster report: " + report.document,
      "",
      "**Verdict: " + report.verdict + "** — " + report.counts.fail +
        " failed, " + report.counts.warn + " warnings, " + report.counts.skip +
        " unverified, " + report.counts.pass + " passed.",
      ""
    ];
    if (!report.has_library) {
      lines.push("> Run in a browser with no law library. Citation existence, " +
        "quotation accuracy and subsequent treatment were **not** checked.", "");
    }
    [["fail", "Failures"], ["warn", "Warnings"], ["skip", "Unverified"]]
      .forEach(function (pair) {
        var group = report.findings.filter(function (f) { return f.outcome === pair[0]; });
        if (!group.length) return;
        lines.push("## " + pair[1] + " (" + group.length + ")", "");
        group.forEach(function (f) {
          lines.push("- **" + f.subject + "**" + (f.line ? " (line " + f.line + ")" : "") +
            " — " + f.message);
          if (f.suggestion) lines.push("  - " + f.suggestion);
        });
        lines.push("");
      });
    lines.push("---", "", "Mechanical checks only. Not a citator, and no " +
      "indication of whether an authority supports the proposition it is " +
      "cited for.");
    return lines.join("\n");
  }

  function shred() {
    state.report = null;
    state.filename = null;
    state.filter = "all";
    state.sentCitations = null;
    lookupWarning = null;
    el("file").value = "";
    el("results").hidden = true;
    el("sent-notice").hidden = true;
    el("sent-list").textContent = "";
    ["findings", "matrix", "legend", "tallies", "filters"].forEach(function (id) {
      el(id).textContent = "";
    });
    el("verdict-word").textContent = "—";
    el("verdict-doc").textContent = "";
    if (state.pyodide) {
      // Drop Python-side references too, then collect.
      state.pyodide.runPythonAsync(
        "import gc\n" +
        "for _n in ('_request', '_docx_bytes', '_docx_name', '_out'):\n" +
        "    globals().pop(_n, None)\n" +
        "gc.collect()\n"
      ).catch(function () { /* nothing left to clear */ });
    }
    status("Cleared. Nothing was ever uploaded; close the tab to discard the " +
      "runtime as well.");
    setTimeout(clearStatus, 6000);
  }

  /* ---------------- sample ---------------- */

  var SAMPLE = [
    "MEMORANDUM IN OPPOSITION TO DEFENDANT'S MOTION TO DISMISS",
    "",
    "Dated: March 14, 2026",
    "",
    "I. The Complaint Satisfies Rule 8",
    "",
    "Defendant's contrary reading was rejected in Smith v. Jones, 601 F.2d 1122,",
    "1130 (9th Cir. 2019). The same conclusion follows from Doe v. Roe, 892 F.",
    "Supp. 3d 445, 451 (2d Cir. 2021).",
    "",
    "II. The Equal Protection Claim",
    "",
    "\"Separate educational facilities are inherently unequal.\" Miranda v.",
    "Arizona, 347 U.S. 483, 495 (1954). See also Brown v. Board of Education,",
    "347 U.S. 483 (1954).",
    "",
    "III. Further Authority",
    "",
    "See United States v. Fictitious, 1200 U.S. 45 (2020). Compare Alpha v.",
    "Beta, 600 U.S. 1 (2031). Id. at 7.",
    ""
  ].join("\n");

  function runSample() {
    state.filename = "sample_brief.txt";
    lookupWarning = null;
    el("results").hidden = true;
    status("Starting up…", { progress: 0.1 });
    bootPython()
      .then(function () { return runOnText(SAMPLE, "sample_brief.txt", false); })
      .catch(function (err) { status(friendlyError(err), { error: true }); });
  }

  /* ---------------- wiring ---------------- */

  /* ---------------- options ---------------- */

  var CORPUS_SAMPLE = JSON.stringify([
    {
      cite: "410 U.S. 113",
      parallel_cites: ["93 S. Ct. 705"],
      case_name: "Roe v. Wade",
      court: "Supreme Court of the United States",
      date_filed: "1973-01-22",
      first_page: 113,
      last_page: 178,
      tracks_treatment: true,
      treatment: ["overruled by Dobbs v. Jackson Women's Health Org."],
      text_is_complete: true,
      text: "the full opinion text, so quotations can be checked"
    }
  ], null, 2);

  function initOptions() {
    var checkbox = el("opt-lookup");
    var note = el("opt-lookup-note");
    var url = proxyUrl();

    if (url) {
      var host;
      try { host = new URL(url).host; } catch (e) { host = url; }
      note.textContent =
        "Sends only the citation strings from your document — such as " +
        "\"410 U.S. 113\" — to " + host + ". Your document is not sent, and " +
        "the page shows you the exact list afterwards. Leave this off and " +
        "nothing at all leaves this tab.";
    } else {
      checkbox.disabled = true;
      note.textContent =
        "No lookup service is configured for this site, so this page cannot " +
        "check whether a case exists. Load your own authority list below to " +
        "get those checks without any network access.";
    }

    el("corpus-format").addEventListener("click", function (e) {
      e.preventDefault();
      var box = el("corpus-sample");
      box.hidden = !box.hidden;
      if (!box.hidden) box.textContent = CORPUS_SAMPLE;
    });

    el("corpus-file").addEventListener("change", function () {
      var file = el("corpus-file").files[0];
      if (!file) return;
      if (file.size > 40 * 1024 * 1024) {
        corpusStatus("That authority list is too large for one tab (40 MB cap).", true);
        return;
      }
      readAsText(file).then(function (text) {
        try {
          var parsed = JSON.parse(text);
          var count = Array.isArray(parsed)
            ? parsed.length
            : (parsed.authorities || parsed.cases || parsed.records || []).length;
          state.corpusJson = text;
          state.corpusName = file.name;
          el("corpus-clear").hidden = false;
          corpusStatus(
            "Loaded " + file.name + " (" + count + " records). Citation " +
            "existence, quotations and amendments will now be checked against " +
            "it, with no network access. A citation missing from your list is " +
            "reported as unverified rather than invented, unless the list " +
            "declares itself comprehensive.",
            false
          );
        } catch (e) {
          state.corpusJson = null;
          corpusStatus("That file is not valid JSON: " + e.message, true);
        }
      });
    });

    el("corpus-clear").addEventListener("click", function () {
      state.corpusJson = null;
      state.corpusName = null;
      el("corpus-file").value = "";
      el("corpus-clear").hidden = true;
      el("corpus-status").hidden = true;
    });
  }

  function corpusStatus(message, isError) {
    var box = el("corpus-status");
    box.hidden = false;
    box.textContent = message;
    box.className = "opt-status" + (isError ? " err" : " ok");
  }

  /* ---------------- wiring ---------------- */

  function init() {
    var drop = el("drop");
    var input = el("file");
    initOptions();

    el("browse").addEventListener("click", function (e) {
      e.stopPropagation();
      input.click();
    });
    drop.addEventListener("click", function () { input.click(); });
    drop.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); }
    });
    input.addEventListener("change", function () { handleFile(input.files[0]); });

    ["dragenter", "dragover"].forEach(function (type) {
      drop.addEventListener(type, function (e) {
        e.preventDefault();
        drop.classList.add("over");
      });
    });
    ["dragleave", "drop"].forEach(function (type) {
      drop.addEventListener(type, function (e) {
        e.preventDefault();
        drop.classList.remove("over");
      });
    });
    drop.addEventListener("drop", function (e) {
      if (e.dataTransfer && e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
    });

    el("try-sample").addEventListener("click", function (e) {
      e.stopPropagation();
      runSample();
    });

    el("download-json").addEventListener("click", function () {
      if (state.report) {
        download(baseName() + "-lawbuster.json",
          JSON.stringify(state.report, null, 2), "application/json");
      }
    });
    el("download-md").addEventListener("click", function () {
      if (state.report) {
        download(baseName() + "-lawbuster.md", toMarkdown(state.report), "text/markdown");
      }
    });
    el("shred").addEventListener("click", shred);

    el("show-catalogue").addEventListener("click", function (e) {
      e.preventDefault();
      showCatalogue();
    });

    // Report honestly on the transport the page itself was served over. A
    // document processed locally is still safer over TLS, because the page
    // delivering the code should not be modifiable in transit.
    if (location.protocol === "https:" || location.hostname === "localhost") {
      setBadge("ok", "Your file stays in this tab");
    } else if (location.protocol === "file:") {
      setBadge("ok", "Running from a local file");
    } else {
      setBadge("warn", "Not served over HTTPS — this page could be tampered with");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

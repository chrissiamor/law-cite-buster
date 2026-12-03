/* Law-Cite-Buster Word add-in.
 *
 * The same checker as the website, in the pane beside the draft. Two things
 * this can do that a website cannot:
 *
 *   1. Read the document without anyone exporting or uploading it.
 *   2. Select the offending text, so a finding is a click away from the words
 *      that caused it.
 *
 * The privacy architecture is unchanged and is the reason this add-in is
 * worth building: Pyodide runs the checker inside the task pane's webview, so
 * a privileged draft is never transmitted. The manifest declares no
 * AppDomains, and the only outbound request is for the WebAssembly runtime.
 *
 * NOT YET EXERCISED. Office.js could not be run in the environment this was
 * written in -- there is no Word here and no access to the Office CDN -- so
 * everything below is written against the documented API and has never
 * executed. The Python it calls is the tested core. See README.md in this
 * folder for what to check first.
 */

(function () {
  "use strict";

  var PYODIDE_VERSION = "0.26.4";
  var PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v" + PYODIDE_VERSION + "/full/";
  var WHEEL = "../vendor/law_cite_buster-0.7.0-py3-none-any.whl";

  var el = function (id) { return document.getElementById(id); };

  var state = { pyodide: null, loading: null, report: null, filter: "all" };

  var LABEL = { fail: "FAIL", warn: "WARN", skip: "UNVERIFIED", pass: "PASS" };
  var GLYPH = { fail: "✕", warn: "!", skip: "?", pass: "✓" };

  /* ---------------- Office bootstrap ----------------
   *
   * Office.js is fetched from Microsoft's CDN by taskpane.html. When that
   * request fails, and a network that blocks appsforoffice.microsoft.com is
   * the ordinary reason, `Office` is simply not defined here and the first
   * call throws before a single listener is attached. The pane still paints
   * in full, so what the reader gets is a healthy-looking panel whose button
   * does nothing: the dead-control-that-looks-alive this file goes out of its
   * way to avoid everywhere else.
   *
   * Office.js can also load and then never complete the handshake with the
   * host. That ends in the same place, so it gets the same treatment on a
   * timer. */

  if (typeof Office === "undefined") {
    bootFailed(
      "Office.js did not load, so this pane cannot reach Word. It is served " +
      "from appsforoffice.microsoft.com, and a network that blocks that host " +
      "will stop the add-in here. Check the connection, then close the pane " +
      "and open it again."
    );
  } else {
    var readyTimer = setTimeout(function () {
      bootFailed(
        "Word did not finish handing over to this pane. Close it and open it " +
        "again from the Home tab."
      );
    }, 15000);

    Office.onReady(function (info) {
      clearTimeout(readyTimer);
      if (info.host !== Office.HostType.Word) {
        status("This add-in works in Word.", true);
        return;
      }
      el("run").addEventListener("click", run);
      el("recheck").addEventListener("click", run);
      el("copy").addEventListener("click", copyReport);
    });
  }

  /* A pane that cannot reach Word can do nothing useful. Say why, and take
   * the controls out of service rather than leaving them inviting. */
  function bootFailed(message) {
    status(message, true);
    ["run", "recheck", "copy"].forEach(function (id) {
      var button = el(id);
      if (button) { button.disabled = true; }
    });
  }

  function status(message, isError) {
    var box = el("status");
    box.hidden = false;
    box.className = "status" + (isError ? " err" : "");
    box.textContent = message;
  }

  function clearStatus() { el("status").hidden = true; }

  /* ---------------- reading the document ---------------- */

  /* Paragraphs joined with newlines rather than body.getText().
   *
   * getText() flattens the document, which welds a case name onto the line
   * above it and costs citation recall for exactly the same reason the PDF
   * path has to rebuild lines from glyph positions. Paragraphs also give line
   * numbers that correspond to something a person can find. */
  function readDocument() {
    return Word.run(function (context) {
      var paragraphs = context.document.body.paragraphs;
      paragraphs.load("items/text");
      return context.sync().then(function () {
        return paragraphs.items.map(function (p) { return p.text; }).join("\n");
      });
    });
  }

  /* ---------------- python ---------------- */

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
    state.loading = loadScript(PYODIDE_URL + "pyodide.js")
      .then(function () {
        status("Starting the checker (about 10 MB, once)…");
        return window.loadPyodide({ indexURL: PYODIDE_URL });
      })
      .then(function (py) {
        status("Installing Law-Cite-Buster…");
        // pyyaml: the vendored CiteURL reads its citation templates with it.
        return py.loadPackage(["micropip", "pyyaml"]).then(function () {
          return py.runPythonAsync(
            "import micropip\n" +
            "await micropip.install('" + WHEEL + "')\n" +
            "import lawcitebuster.web as web\n" +
            "web.version()\n"
          ).then(function () { state.pyodide = py; return py; });
        });
      })
      .catch(function (err) { state.loading = null; throw err; });
    return state.loading;
  }

  /* ---------------- run ---------------- */

  function run() {
    el("results").hidden = true;
    el("intro").hidden = true;
    status("Reading the document…");

    bootPython()
      .then(readDocument)
      .then(function (text) {
        if (!text || !text.replace(/\s/g, "")) {
          status("This document appears to be empty.", true);
          return null;
        }
        status("Checking " + text.length.toLocaleString() + " characters…");
        var request = JSON.stringify({
          text: text,
          name: (Office.context.document.url || "document").split(/[\\/]/).pop()
        });
        text = null;
        var py = state.pyodide;
        py.globals.set("_request", request);
        return py.runPythonAsync("web.analyze_json(_request)").then(function (raw) {
          py.globals.set("_request", null);
          return raw;
        });
      })
      .then(function (raw) {
        if (!raw) return;
        var report = JSON.parse(raw);
        if (report.error) { status(report.error, true); return; }
        state.report = report;
        state.filter = "all";
        clearStatus();
        render(report);
        el("results").hidden = false;
      })
      .catch(function (err) {
        var message = (err && err.message) ? err.message : String(err);
        if (/Could not load|NetworkError|Failed to fetch/i.test(message)) {
          status("Could not download the checker runtime. Nothing of yours " +
                 "was sent. Check the connection and try again.", true);
        } else {
          status("Something went wrong: " + message, true);
        }
        el("intro").hidden = false;
      });
  }

  /* ---------------- rendering ---------------- */

  function render(report) {
    el("verdict").setAttribute("data-v", report.verdict);
    el("verdict-word").textContent = report.verdict;
    el("verdict-counts").textContent =
      report.counts.fail + " failed · " + report.counts.warn +
      " warnings · " + report.counts.skip + " unverified · " +
      (report.counts.outside ? report.counts.outside + " not covered · " : "") +
      report.counts.pass + " passed";

    var gap = el("gap");
    if (report.counts.skip && !report.has_library) {
      gap.hidden = false;
      gap.textContent =
        report.checks_run.length + " checks ran. The rest need a law " +
        "library, which this pane cannot reach because nothing leaves your " +
        "machine: whether each case exists, whether quoted words appear in " +
        "the opinion, and whether an authority has been overruled. Those are " +
        "marked unverified, which is not the same as passing.";
    } else {
      gap.hidden = true;
    }

    renderTabs(report);
    renderFindings(report);
  }

  function renderTabs(report) {
    var box = el("tabs");
    box.textContent = "";
    [["all", "All"], ["fail", "Failed"], ["warn", "Warnings"],
     ["skip", "Unverified"], ["pass", "Passed"]].forEach(function (pair) {
      var key = pair[0];
      var count = key === "all"
        ? report.findings.filter(function (f) { return f.outcome !== "pass"; }).length
        : report.counts[key];
      if (key !== "all" && !count) return;
      var b = document.createElement("button");
      b.type = "button";
      b.className = "tab";
      b.textContent = pair[1] + " " + count;
      b.setAttribute("aria-pressed", String(state.filter === key));
      b.addEventListener("click", function () {
        state.filter = key;
        renderTabs(report);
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
      if (state.filter === "skip") return f.outcome === "skip" && f.coverage !== "outside";
      return state.filter === "all" || f.outcome === state.filter;
    });

    var empty = el("empty");
    empty.hidden = items.length > 0;
    empty.textContent = state.filter === "pass"
      ? "No checks passed."
      : "Nothing failed. Note the unverified items above before relying on this.";
    if (!items.length) return;

    items.forEach(function (f) {
      var li = document.createElement("li");
      li.className = "finding " + f.outcome;

      var head = document.createElement("div");
      head.className = "fh";
      var chip = document.createElement("span");
      chip.className = "chip " + f.outcome;
      chip.textContent = f.coverage === "outside"
        ? "\u2013 NOT COVERED" : GLYPH[f.outcome] + " " + LABEL[f.outcome];
      head.appendChild(chip);
      var check = document.createElement("span");
      check.className = "check";
      check.textContent = f.check;
      head.appendChild(check);
      li.appendChild(head);

      var subject = document.createElement("p");
      subject.className = "subject";
      subject.textContent = f.subject;
      li.appendChild(subject);

      var msg = document.createElement("p");
      msg.className = "msg";
      msg.textContent = f.message;
      li.appendChild(msg);

      if (f.suggestion) {
        var fix = document.createElement("p");
        fix.className = "fix";
        fix.textContent = f.suggestion;
        li.appendChild(fix);
      }

      var actions = document.createElement("div");
      actions.className = "actions";

      // The thing a website cannot do: take you to the words.
      if (f.locator) {
        var jump = document.createElement("button");
        jump.type = "button";
        jump.className = "link";
        jump.textContent = "Show in document";
        jump.addEventListener("click", function () { selectInDocument(f.locator, jump); });
        actions.appendChild(jump);
      }
      if (f.url) {
        var read = document.createElement("a");
        read.href = f.url;
        read.target = "_blank";
        read.rel = "noopener";
        read.className = "link";
        read.textContent = "Read the authority";
        actions.appendChild(read);
      }
      if (actions.childNodes.length) li.appendChild(actions);

      list.appendChild(li);
    });
  }

  /* Select the offending text in the document.
   *
   * Word's search does not cross a paragraph mark and caps the query length,
   * which is why the locator from the Python side is a bare citation rather
   * than a full label with its case name. If the search misses, say so rather
   * than failing silently: a dead button that looks alive is worse than one
   * that explains itself. */
  function selectInDocument(locator, button) {
    var query = String(locator).slice(0, 250);
    Word.run(function (context) {
      var results = context.document.body.search(query, { matchCase: false });
      results.load("items");
      return context.sync().then(function () {
        if (!results.items.length) {
          button.textContent = "Not found in text";
          button.disabled = true;
          return context.sync();
        }
        results.items[0].select();
        return context.sync();
      });
    }).catch(function () {
      button.textContent = "Could not select";
      button.disabled = true;
    });
  }

  /* ---------------- copy ---------------- */

  function copyReport() {
    var report = state.report;
    if (!report) return;
    var lines = [
      "Law-Cite-Buster report: " + report.document,
      "Verdict: " + report.verdict,
      report.counts.fail + " failed, " + report.counts.warn + " warnings, " +
        report.counts.skip + " unverified, " +
        (report.counts.outside ? report.counts.outside + " not covered, " : "") +
        report.counts.pass + " passed",
      ""
    ];
    if (!report.has_library) {
      lines.push("No law library was reachable: citation existence, quotation " +
                 "accuracy and subsequent treatment were NOT checked.", "");
    }
    [["fail", "Failures"], ["warn", "Warnings"], ["skip", "Unverified"]]
      .forEach(function (pair) {
        var group = report.findings.filter(function (f) { return f.outcome === pair[0]; });
        if (!group.length) return;
        lines.push(pair[1] + " (" + group.length + ")");
        group.forEach(function (f) {
          lines.push("  - " + f.subject + (f.line ? " (line " + f.line + ")" : "") +
                     ": " + f.message);
        });
        lines.push("");
      });
    lines.push("Mechanical checks only. Not a citator, and no indication of " +
               "whether an authority supports the proposition it is cited for.");

    var text = lines.join("\n");
    var done = function () { status("Report copied to the clipboard."); setTimeout(clearStatus, 4000); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text, done); });
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, done) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "absolute";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); done(); }
    catch (e) { status("Could not copy. Select the findings and copy manually.", true); }
    document.body.removeChild(area);
  }
})();

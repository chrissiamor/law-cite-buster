# Law-Cite-Buster for Word

The same checker, in a pane beside the draft. Two things this does that the
website cannot:

1. **Reads the document in place**: nobody exports a PDF or uploads anything.
2. **Takes you to the problem**: every finding has a *Show in document*
   button that selects the offending text in Word.

The privacy architecture is unchanged, and it is the reason this is worth
building. Pyodide runs the checker inside the task pane's webview, so a
privileged draft never leaves the machine. The manifest declares no
`AppDomains`; the only outbound request is for the WebAssembly runtime.

## Read this before you trust it

**None of this has ever run.** There is no Word and no access to the Office
CDN in the environment it was written in, so `taskpane.js` is written against
the documented Office.js API and has never executed. The Python it calls is
the tested core, 238 tests, but everything between Word and that core is
unverified.

Where I would expect trouble first, in order:

1. **`Word.run` paragraph reading.** `readDocument()` loads
   `body.paragraphs` and joins `items/text` with newlines rather than calling
   `body.getText()`, because a flattened document welds case names onto the
   line above and costs citation recall. If paragraph loading misbehaves, the
   whole run returns nothing.
2. **Pyodide inside the Office webview.** It works in browsers; the Word
   webview is a different host, and on Windows it is WebView2 while on Mac it
   is WKWebView. The wheel is loaded by relative path (`../vendor/`), which
   assumes the pane and the wheel are served from the same deployment.
3. **`body.search()` for *Show in document*.** Word's search will not cross a
   paragraph mark and caps query length, which is why the locator comes from
   Python as a bare citation (`601 F.2d 1122`) rather than a full label with
   its case name. If a search misses, the button says so rather than failing
   silently.

## Setup

```bash
python site/addin/configure.py <your-github-username>
```

That rewrites the manifest to point at your Pages deployment and mints a
fresh add-in GUID. Then push, enable **Settings → Pages → Source: GitHub
Actions**, and wait for the deploy.

Check the pane loads in a plain browser first, it is faster to debug there
than inside Word:

```
https://<you>.github.io/lawcitebuster/addin/taskpane.html
```

It will report that Office is missing, which is expected; what you are
checking is that Pyodide boots and the wheel installs.

## Sideloading

**Word on the web**: easiest for a first test. Insert → Add-ins → Upload My
Add-in → pick `manifest.xml`.

**Windows**: put `manifest.xml` in a shared folder, then File → Options →
Trust Center → Trust Center Settings → Trusted Add-in Catalogs, add the
folder's path, tick *Show in Menu*, restart Word. The add-in appears under
Insert → My Add-ins → Shared Folder.

**Mac**: copy `manifest.xml` into:

```
~/Library/Containers/com.microsoft.Word/Data/Documents/wef/
```

Create `wef` if it isn't there, then restart Word. It appears under Insert →
My Add-ins.

Then: **Home → Law-Cite-Buster → Check citations**.

## What a user sees

Same four-valued model as everywhere else. On a local install with no law
library reachable, roughly half the checks run and the rest report
*unverified*: never *passed*. The pane says so above the findings, because a
lawyer who reads a clean pane as "my citations are real" has been misled by
the tool rather than helped by it.

## If you ship this

The icons are the Law-Cite-Buster mark, generated from `site/brand/tile.svg`: a check
inside parentheses, reversed out of a claret tile. The 16px icon is a separate
drawing (`site/brand/favicon.svg`) that drops the parentheses, because three
thin strokes smear together at that size. Regenerate any size with:

    rsvg-convert -w 80 -h 80 ../brand/tile.svg -o icon-80.png

AppSource submission needs a privacy policy URL, a support URL, and a GUID
you control. The `configure.py` GUID is fine for sideloading but mint a
stable one for submission and keep it.

Worth knowing: this is where the commercial argument lives. A pane inside
Word is the workflow lawyers actually have, the website asks them to export
a PDF mid-draft, which they will not do. Everything else in this repo is
infrastructure for this surface.

# Setup: the two things only you can do

Repository settings cannot be changed through the session's GitHub proxy, so
these two are yours. Both are clicks, not commands.

## 1. Make the repository public

```
https://github.com/chrissiamor/vericite/settings
  → General → Danger Zone → Change visibility → Make public
```

Needed because **GitHub Pages requires a public repo on the free plan**, and
Pages is what serves the Word add-in over HTTPS. Alternatives if you would
rather not publish: GitHub Pro/Team, or host `site/` anywhere else with HTTPS
and point `site/addin/manifest.xml` at it instead.

Before you click: the name. VERICITE is a live registered trademark owned by
Turnitin, LLC (reg. 4880326, Class 42, incontestable), and its recorded
pseudo mark is "VERI CITE". A private repo is one thing; a public one under
that name is a step further. Renaming is one commit. Not legal advice, but worth
a trademark attorney's half hour before the name goes on a domain or an
AppSource listing.

## 2. Turn on Pages

```
https://github.com/chrissiamor/vericite/settings/pages
  → Build and deployment → Source: GitHub Actions
```

That is all. `.github/workflows/pages.yml` already handles the rest: it
rebuilds the wheel from source, rewrites the `WHEEL` constant in both the
site and the add-in, and deploys `site/`.

The site lands at **https://chrissiamor.github.io/vericite/**
The add-in pane at **https://chrissiamor.github.io/vericite/addin/taskpane.html**

## Then: check the pane in a browser first

Faster to debug outside Word than inside it:

```
https://chrissiamor.github.io/vericite/addin/taskpane.html
```

It will say Office is missing, which is expected. What you are checking is that
Pyodide boots and the wheel installs without error. If that page works, the
hard part works.

## Then: sideload into Word

The manifest is already configured for your deployment.

**Word on the web** (easiest first test), Insert → Add-ins → Upload My
Add-in → `site/addin/manifest.xml`.

**Mac**: copy the manifest into:
```
~/Library/Containers/com.microsoft.Word/Data/Documents/wef/
```
Create `wef` if missing, restart Word, then Insert → My Add-ins.

**Windows**: put the manifest in a folder, then File → Options → Trust
Center → Trust Center Settings → Trusted Add-in Catalogs, add that folder,
tick *Show in Menu*, restart Word.

Then **Home → Veri-Cite → Check citations**.

## What to expect the first time

The add-in has never run anywhere. `site/addin/README.md` lists where I would
expect trouble, in order: paragraph reading via `Word.run`, then Pyodide
inside the Office webview, then `body.search()` for *Show in document*.

Open your browser's Network tab while it runs. You should see requests for
the pane, the stylesheet, the script and the WebAssembly runtime from
jsDelivr, and no request carrying your document. That is the whole claim,
and it is checkable.

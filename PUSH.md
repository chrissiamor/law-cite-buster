# Pushing this to GitHub

The repo is complete: 10 commits, clean tree, tests green. Two ways to get it up.

## If you want me to do it

Connect GitHub at claude.ai → Settings → Connectors, then say "push it".
I'll create the repo and push. Right now `gh` reports no linked account.

## If you'd rather do it yourself

```bash
tar xzf lawbuster-repo-0.6.0.tar.gz
cd lawbuster-repo

gh repo create lawbuster --public --source=. --push
# or, without the gh CLI:
#   git remote add origin git@github.com:<you>/lawbuster.git
#   git push -u origin main
```

Nothing is staged or half-committed — `git log` should show 10 commits and
`git status` should be clean.

## Turning the site on

Settings → Pages → Source: **GitHub Actions**. The workflow in
`.github/workflows/pages.yml` runs on push, rebuilds the wheel from source
and deploys `site/`. Your site lands at
`https://<you>.github.io/lawbuster/`.

The wheel is deliberately **not** committed — it's a build artifact, and a
stale one would mean the page ships checks that no longer match the code. CI
rebuilds it. To run the site locally:

```bash
pip install build
make serve        # builds the wheel, serves on :8000
```

It has to be *served*, not opened as a `file://` URL, because `micropip`
fetches the wheel over HTTP.

## First things to check once CI runs

Three things in this repo have never been executed anywhere, and the first
CI run is where they get their first real test:

1. **The eyecite bridge.** CI installs it; this machine couldn't build its C
   extensions. If `parse.py`'s eyecite path is wrong, the integrations job
   is where you'll see it.
2. **Pyodide and pdf.js.** No CDN access here. `make serve`, then open the
   page and press "try a sample brief".
3. **The CourtListener and eCFR backends.** Written against documented APIs,
   never called. `site/proxy/README.md` has the deployment steps.

Everything else — 238 tests with integrations installed, 216 plus 22 skips
bare — has actually run.

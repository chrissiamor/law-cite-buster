# Pushing this to GitHub

The repo is complete: 12 commits, clean tree, tests green.

## One step for you, then I can take over

My GitHub credential in this session is scoped to repositories already
configured for it, so I can push to a repo that exists but cannot create one.
Make an **empty** repo, no README, no .gitignore, no license, or the first
push will conflict:

```
https://github.com/new
  Name:        lawcitebuster
  Visibility:  your call, see the note below
  Initialize:  nothing. No README, no .gitignore, no license.
```

Then tell me "it's created" and I'll attach and push the whole history.

## Or do it yourself

```bash
tar xzf lawcitebuster-repo-0.7.0.tar.gz
cd lawcitebuster-repo
git remote add origin git@github.com:chrissiamor/law-cite-buster.git
git push -u origin main
```

## Public or private?

I left this to you deliberately, because you asked about monetising it and
publishing is hard to undo, forks and archives outlive a visibility change.

The tension: **GitHub Pages needs a public repo on the free plan.** Pages is
what hosts the website and, more importantly, the Word add-in, which must be
served over HTTPS from a fixed URL. So:

- **Public**: Pages works, the add-in can be sideloaded, and open-source
  credibility is the open-core play I'd argue for anyway.
- **Private**: nothing is disclosed, but you need GitHub Pro/Team for Pages,
  or another HTTPS host for `site/`.

Start private if you're unsure. Flipping to public later costs nothing;
flipping back doesn't really work.

## After the push

**1. Turn on Pages**: Settings → Pages → Source: **GitHub Actions**. The
workflow rebuilds the wheel from source and deploys `site/`. Lands at
`https://chrissiamor.github.io/law-cite-buster/`.

**2. Configure the Word add-in**

```bash
python site/addin/configure.py chrissiamor
git commit -am "Point the add-in at Pages" && git push
```

Then sideload `site/addin/manifest.xml`: steps per platform are in
`site/addin/README.md`.

**3. Watch the first CI run.** Four things in this repo have never been
executed anywhere, and CI is their first real test:

| What | Where it first runs |
|---|---|
| The eyecite bridge | CI `integrations` job, its C deps wouldn't build locally |
| Pyodide + pdf.js | `make serve`, then press "try a sample brief" |
| The Word add-in | Sideload and press Check citations |
| CourtListener / eCFR backends | `site/proxy/README.md` |

Everything else, 238 tests with integrations installed, 216 plus 22 skips
bare, has actually run.

## Local checks before you push

```bash
make test        # 216 pass, 22 skip
make test-all    # 238 pass
make serve       # builds the wheel, serves the site on :8000
```

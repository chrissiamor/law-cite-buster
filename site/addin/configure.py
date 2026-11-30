#!/usr/bin/env python3
"""Point the add-in manifest at your own GitHub Pages deployment.

Office add-ins load their task pane over HTTPS from a fixed URL, so the
manifest has to name your deployment before Word can open it.

    python site/addin/configure.py <your-github-username>

Run it again any time the URL changes. It only rewrites the placeholders, so
it is safe to re-run.
"""

from __future__ import annotations

import pathlib
import sys
import uuid

HERE = pathlib.Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.xml"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    user = argv[1].strip().strip("/")
    if not user or "/" in user:
        print("Give a bare GitHub username, e.g. `configure.py chrissiamor`")
        return 2

    text = MANIFEST.read_text(encoding="utf-8")
    if "YOURNAME" not in text:
        print("Already configured. Edit manifest.xml directly to change the URL.")
        return 0

    text = text.replace("YOURNAME", user)
    # A fresh GUID per install, so two sideloaded copies never collide.
    text = text.replace(
        "7c1e4a92-6b3d-4f08-9a51-2d8e6f4b1c73", str(uuid.uuid4())
    )
    MANIFEST.write_text(text, encoding="utf-8")

    print(f"manifest.xml now points at https://{user}.github.io/lawcitebuster/addin/")
    print("Next: enable GitHub Pages, wait for the deploy, then sideload")
    print("site/addin/manifest.xml into Word. See site/addin/README.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

"""Text extraction from the formats legal documents actually arrive in.

``.docx`` is handled with the standard library alone (it is a zip of XML), so
briefs and contracts can be busted without installing anything.  ``.pdf``
needs an optional dependency and says so clearly rather than silently
returning an empty document, which would otherwise read as a clean report.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
import zipfile

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ExtractionError(RuntimeError):
    """Raised when a file cannot be turned into text."""


def _docx_to_text(path: str) -> str:
    """Extract paragraph text from a .docx, including footnotes and endnotes.

    Footnotes matter here: in a brief, a large share of the citations live in
    them, and a checker that silently ignored them would miss most of what it
    exists to find.
    """
    chunks: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            for member in ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml"):
                if member not in names:
                    continue
                root = ET.fromstring(zf.read(member))
                for para in root.iter(f"{_W}p"):
                    parts: list[str] = []
                    for node in para.iter():
                        tag = node.tag
                        if tag == f"{_W}t" and node.text:
                            parts.append(node.text)
                        elif tag == f"{_W}tab":
                            parts.append("\t")
                        elif tag in (f"{_W}br", f"{_W}cr"):
                            parts.append("\n")
                    line = "".join(parts).strip()
                    if line:
                        chunks.append(line)
    except zipfile.BadZipFile as exc:
        raise ExtractionError(f"{path} is not a readable .docx file") from exc
    if not chunks:
        raise ExtractionError(f"No text found in {path}")
    return "\n\n".join(chunks)


def _pdf_to_text(path: str) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except Exception as exc:
            raise ExtractionError(
                "Reading PDFs needs an extra package. Install one with "
                "`pip install pypdf`, or convert the file to text first. "
                "Refusing to continue, because an empty document would be "
                "reported as clean."
            ) from exc
    reader = PdfReader(path)
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - a bad page should not lose the rest
            pages.append("")
    text = "\n\n".join(pages)
    if not text.strip():
        raise ExtractionError(
            f"{path} yielded no extractable text. It is probably a scan; "
            "run OCR over it first."
        )
    return text


def _strip_markdown(text: str) -> str:
    """Light markdown cleanup that preserves offsets reasonably well."""
    # Only remove inline emphasis markers, which otherwise break case names.
    text = re.sub(r"(?<!\w)\*{1,3}(?=\S)", "", text)
    text = re.sub(r"(?<=\S)\*{1,3}(?!\w)", "", text)
    text = re.sub(r"(?<!\w)_{1,2}(?=\S)", "", text)
    text = re.sub(r"(?<=\S)_{1,2}(?!\w)", "", text)
    return text


def read_text(path: str) -> tuple[str, str]:
    """Return ``(text, label)`` for a path.  ``-`` reads standard input."""
    if path == "-":
        import sys

        return sys.stdin.read(), "<stdin>"

    if not os.path.exists(path):
        raise ExtractionError(f"No such file: {path}")

    ext = os.path.splitext(path)[1].lower()
    label = os.path.basename(path)

    if ext == ".docx":
        return _docx_to_text(path), label
    if ext == ".pdf":
        return _pdf_to_text(path), label
    if ext in (".doc", ".rtf", ".pages"):
        raise ExtractionError(
            f"{ext} is not supported. Save the file as .docx, .pdf or .txt first."
        )

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    if ext in (".md", ".markdown"):
        text = _strip_markdown(text)
    return text, label

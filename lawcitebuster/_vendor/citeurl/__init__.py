"""CiteURL 12.0.4, vendored from github.com/raindrum/citeurl (MIT, see LICENSE.md).

Unchanged except for this file. Upstream's __init__ imports the Markdown
extension unconditionally, and that module imports `markdown`, which CiteURL
does not declare as a dependency. Law-Cite-Buster never uses the extension,
so the import is guarded: CiteURL now needs only pyyaml, which Pyodide ships.
cli.py and web/ are not vendored; nothing here calls them.
"""
from .citation import Citation
from .citator import Citator, Template, cite, list_cites, insert_links
from .authority import Authority, list_authorities
from .tokens import TokenType, TokenOperation, StringBuilder

try:  # only needed by Python-Markdown users; never by Law-Cite-Buster
    from .mdx import makeExtension
except ImportError:  # pragma: no cover - depends on the environment
    pass

"""Règles du bac à sable des plugins Figma (SES) appliquées au code source.

Figma rejette tout le fichier du plugin s'il contient, même dans un
commentaire ou une chaîne : une « expression import » (`import(`,
`import //`, `import /*`) ou un commentaire HTML (`<!--`, `-->`).
Erreur observée dans Figma Desktop :
« SyntaxError: possible import expression rejected around line 1 ».
"""
import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "figma_plugin" / "code.js"

# Motifs repris des contrôles de SES (rejectImportExpressions /
# rejectHtmlComments), appliqués au texte brut comme le fait Figma.
IMPORT_PATTERN = re.compile(r"(^|[^.]|\.\.\.)\bimport(\s*(?:\(|/[/*]))", re.M)
HTML_COMMENT_PATTERN = re.compile(r"(?:<!--|-->)")


def _lines(pattern, text):
    return [text.count("\n", 0, m.start()) + 1 for m in pattern.finditer(text)]


def test_plugin_has_no_import_expression():
    text = PLUGIN.read_text(encoding="utf-8")
    assert not _lines(IMPORT_PATTERN, text), (
        f"« import( » interdit par Figma aux lignes {_lines(IMPORT_PATTERN, text)}"
    )


def test_plugin_has_no_html_comment():
    text = PLUGIN.read_text(encoding="utf-8")
    assert not _lines(HTML_COMMENT_PATTERN, text), (
        f"commentaire HTML interdit aux lignes {_lines(HTML_COMMENT_PATTERN, text)}"
    )


def test_rules_detect_the_observed_failure():
    """Garde-fou : le motif détecte bien le cas réel corrigé."""
    assert IMPORT_PATTERN.search("// depuis le dernier import (valeur)")
    assert IMPORT_PATTERN.search("x = import('a')")
    assert not IMPORT_PATTERN.search("function importBundle(message) {}")
    assert not IMPORT_PATTERN.search("obj.import(1)")

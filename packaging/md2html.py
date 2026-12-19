"""Markdown -> druckfertiges HTML (A4) für die gnos-Handbücher.

Bauwerkzeug, keine Laufzeitabhängigkeit von gnos. Aufruf:

    python3 packaging/md2html.py <quelle.md> <ziel.html> <version>

Ersetzt in der Quelle den Platzhalter ``__VERSION__`` durch die angegebene
Version und fuegt Zeilen der Form ``{{include: pfad.md}}`` (Pfad relativ
zur Quelle, auch verschachtelt) ein. Schreibt ein eigenständiges
HTML-Dokument mit eingebettetem Druck-CSS. Das Ergebnis wird anschließend von Chrome/Chromium als PDF
gedruckt (siehe ``packaging/build_handbuecher_pdf.sh``).
"""
import re, sys, unicodedata
from pathlib import Path
import markdown


def slugify(value, separator="-"):
    # wie GitHub: klein, Satzzeichen weg (Unicode-Buchstaben bleiben), Leerzeichen -> '-'
    value = value.strip().lower()
    value = "".join(ch for ch in value if ch.isalnum() or ch in " -_")
    return value.replace(" ", "-")


# Druck-CSS: A4 mit Rand, Überschriften in Dunkelrot, Tabellen und Bilder
# so umbrechen, dass nichts über den Seitenrand läuft.
CSS = """
@page { size: A4; margin: 16mm 15mm 16mm 15mm; }
body { font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 10.5pt; line-height: 1.45; color: #1a1a1a; }
h1 { font-size: 22pt; color: #8b0000; border-bottom: 3px solid #8b0000; padding-bottom: 4px; }
h2 { font-size: 16pt; color: #8b0000; border-bottom: 1px solid #ccc; margin-top: 1.6em; break-after: avoid; }
h2 { break-before: page; }
h3 { font-size: 12.5pt; color: #222; margin-top: 1.3em; break-after: avoid; }
h4 { font-size: 11pt; break-after: avoid; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: 9pt; background: #f2f2f2; padding: 0 2px; border-radius: 2px; }
pre { background: #f4f4f4; border-left: 3px solid #8b0000; padding: 6px 8px; font-size: 8.6pt; white-space: pre-wrap; word-break: break-word; break-inside: avoid; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; font-size: 8.8pt; margin: 0.6em 0; }
th, td { border: 1px solid #bbb; padding: 3px 5px; vertical-align: top; text-align: left; }
th { background: #8b0000; color: #fff; }
tr { break-inside: avoid; }
tr:nth-child(even) td { background: #faf5f5; }
td code { white-space: normal; word-break: break-word; }
p img { display: block; max-width: 100%; max-height: 125mm; margin: 0.4em auto 0.2em auto; border: 1px solid #ccc; }
p:has(img) { break-inside: avoid; break-after: avoid; text-align: center; font-size: 9pt; }
p:has(img) + ul { break-before: avoid; }
ul, ol { margin-top: 0.2em; }
hr { display: none; }
a { color: #8b0000; text-decoration: none; }
"""


INCLUDE_RE = re.compile(r"^\{\{include:\s*([^}\s]+)\s*\}\}\s*$", re.M)


def expand_includes(text: str, base: Path, depth: int = 0) -> str:
    """Ersetzt {{include: datei.md}} durch den Dateiinhalt (gemeinsame Teile)."""
    if depth > 5:
        raise SystemExit("include nesting too deep")

    def repl(m):
        part = base / m.group(1)
        if not part.is_file():
            raise SystemExit(f"include fehlt: {part}")
        return expand_includes(part.read_text(encoding="utf-8"), part.parent, depth + 1).rstrip("\n")

    return INCLUDE_RE.sub(repl, text)


LIST_RE = re.compile(r"^(\s*)([-*]|\d+\.)\s")


def fix_nested_lists(text: str) -> str:
    """Python-Markdown braucht vor einer eingerueckten Unterliste eine Leerzeile.

    Fuegt sie ein, wenn ein eingerueckter Listenpunkt (4+ Leerzeichen) direkt
    auf einen Text oder einen weniger eingerueckten Listenpunkt folgt.
    Codebloecke (```) bleiben unberuehrt.
    """
    out, fence, prev = [], False, ""
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        m = LIST_RE.match(line)
        if not fence and m and len(m.group(1)) >= 4 and prev.strip():
            pm = LIST_RE.match(prev)
            if pm is None or len(pm.group(1)) < len(m.group(1)):
                out.append("")
        elif (not fence and m and len(m.group(1)) == 0 and prev.strip() and LIST_RE.match(prev) is None
                and not prev.startswith(("#", "|", "<", " ", "!", ">")) and not prev.strip().startswith("```")):
            out.append("")   # Liste direkt nach einem Absatz: Leerzeile ergaenzen
        out.append(line)
        prev = line
    return "\n".join(out)


def convert(src: Path, dst: Path, version: str) -> None:
    """Wandelt eine Markdown-Datei in ein HTML-Dokument mit Druck-CSS um."""
    text = expand_includes(src.read_text(encoding="utf-8"), src.parent)
    text = text.replace("__VERSION__", version)
    text = fix_nested_lists(text)
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "attr_list", "sane_lists"],
                           extension_configs={"toc": {"slugify": slugify}})
    body = md.convert(text)
    title = re.search(r"^# (.+)$", text, re.M)
    title = title.group(1) if title else src.stem
    # Bildunterschrift aus dem alt-Text sichtbar machen
    body = re.sub(r'<p><img alt="([^"]*)" src="([^"]+)" ?/?></p>',
                  r'<p><img alt="\1" src="\2"><br><em>\1</em></p>', body)
    css = CSS
    if src.name.startswith("gnos-modul-"):
        # Module haben kurze Teile: kein Seitenumbruch vor jedem Abschnitt
        css += "\nh2 { break-before: auto; }\n"
    lang = "en" if src.name.startswith("gnos-manual-") else "de"
    dst.write_text(f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><title>{title}</title>'
                   f'<style>{css}</style></head><body>{body}</body></html>', encoding="utf-8")


if __name__ == "__main__":
    convert(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else "")

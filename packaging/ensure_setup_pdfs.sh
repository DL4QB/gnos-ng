#!/usr/bin/env bash
# Stellt sicher, dass die beiden Setup-Handbuch-PDFs der aktuellen Version
# im Zielordner liegen (gleicher Ordner wie die Release-Pakete):
#   gnos-handbuch-setup-linux-<version>.pdf
#   gnos-handbuch-setup-windows-<version>.pdf
# Sind sie vorhanden und neuer als alle Quellen (Markdown, gemeinsame Teile,
# Bilder), werden sie wiederverwendet, sonst neu gebaut. Schlaegt der Bau
# fehl, endet das Skript mit Fehler: das ist ein Release-Blocker (AGENTS.md,
# "Setup-Handbuecher"); Pakete duerfen dann nicht ohne Handbuch erscheinen.
#
# Aufruf: packaging/ensure_setup_pdfs.sh <zielordner>
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
DOCS="$ROOT/docs/handbuecher"
OUTDIR="${1:?usage: packaging/ensure_setup_pdfs.sh <zielordner>}"
VERSION="$(cd "$ROOT" && python3 -c 'import gnos_ng; print(gnos_ng.__version__)')"
mkdir -p "$OUTDIR"

fresh=1
for os in linux windows; do
    pdf="$OUTDIR/gnos-handbuch-setup-$os-$VERSION.pdf"
    if [ ! -s "$pdf" ]; then
        fresh=0
        continue
    fi
    # Quellen neuer als das PDF -> neu bauen
    if [ -n "$(find "$DOCS/gnos-handbuch-setup-$os.md" "$DOCS/teile" "$DOCS/images" \
            "$HERE/md2html.py" -newer "$pdf" -type f -print -quit 2>/dev/null)" ]; then
        fresh=0
    fi
done

if [ "$fresh" = 1 ]; then
    echo "Setup-Handbuch-PDFs $VERSION sind aktuell ($OUTDIR)"
    exit 0
fi

"$HERE/build_handbuecher_pdf.sh" --setup "$OUTDIR"
for os in linux windows; do
    [ -s "$OUTDIR/gnos-handbuch-setup-$os-$VERSION.pdf" ] \
        || { echo "FEHLER: Setup-Handbuch $os fehlt nach dem Bau" >&2; exit 1; }
done

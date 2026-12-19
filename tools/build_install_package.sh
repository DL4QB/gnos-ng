#!/usr/bin/env bash
# Baut Installationsverzeichnis, Tarball und Standard-Windows-ZIP.
#
# Aufruf: tools/build_install_package.sh
# Ziel:   <out>/gnos-ng-install
#         <out>/gnos-ng-install-<version>.tar.gz
#         <out>/gnos-ng-windows-<version>.zip
#
# <out> ist standardmaessig der Elternordner des Projekts
# (/home/USER/gnos, siehe AGENTS.md).  Mit der
# Umgebungsvariable OUT_DIR laesst es sich umstellen (z. B. fuer Tests in
# einem temporaeren Verzeichnis); INSTALL_DIR ueberschreibt weiterhin nur
# das Installationsverzeichnis.  Das Standard-Windows-ZIP enthaelt
# gnos-ng/ (Inhalt des Installationsverzeichnisses) und windows/ (ohne
# Unterverzeichnis portable/).  Agentendateien (.opencode*, .claude) und
# AGENTS.md duerfen nie in ein Paket gelangen; die gemeinsame Liste steht
# in packaging/package_excludes.txt (auch fuer build_portable.sh).
#
# Baut Installationspakete inklusive Setup-Handbuch (handbuch/*.pdf, wird
# bei Bedarf mit packaging/ensure_setup_pdfs.sh nach <out> gebaut). Die
# uebrigen Handbuch-PDFs gibt es nur auf ausdruecklichen Auftrag.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(cd "$HERE" && python3 -c 'import gnos_ng; print(gnos_ng.__version__)')"
PARENT="${OUT_DIR:-$(dirname "$HERE")}"
DEST="${INSTALL_DIR:-$PARENT/gnos-ng-install}"
TARBALL="$PARENT/gnos-ng-install-$VERSION.tar.gz"
ZIP="$PARENT/gnos-ng-windows-$VERSION.zip"

die() { printf 'FEHLER: %s\n' "$*" >&2; exit 1; }

# Ohne windows/ kein Standard-ZIP: lieber klar abbrechen als ein
# unvollstaendiges Paket zu hinterlassen.
[ -d "$HERE/windows" ] || die "$HERE/windows fehlt -- Standard-Windows-ZIP nicht baubar"

mkdir -p "$PARENT"
rm -rf "$DEST"
mkdir -p "$DEST"

rsync -a \
    --exclude-from="$HERE/packaging/package_excludes.txt" \
    --exclude 'packaging' \
    --exclude 'windows' \
    --exclude 'remove.cmd' \
    "$HERE/" "$DEST/"

# Nicht mehr benoetigte Entwickler-/Offline-Dateien entfernen.
rm -f "$DEST/install_mercury.sh" \
      "$DEST/tools/build_mercury_deb.sh" \
      "$DEST/tools/build_install_package.sh"

cp "$HERE/packaging/LOS-GEHTS.txt" "$DEST/LOS-GEHTS.txt"
# Symbol des Linux-Desktop-Icons (setup.sh); ohne Pillow entfaellt es.
python3 "$HERE/packaging/make_icon.py" "$DEST/gnos-ng.png" \
    || printf 'WARNUNG: Linux-Symbol nicht erzeugt (Pillow fehlt?)\n' >&2

chmod +x "$DEST/setup.sh" "$DEST/gnos-service.sh"
chmod +x "$DEST/examples/"*.sh 2>/dev/null || true

# Setup-Handbuch (PDF) gehoert zu jedem Paket; ohne PDF kein Paket
# (Release-Blocker, AGENTS.md "Setup-Handbuecher").
"$HERE/packaging/ensure_setup_pdfs.sh" "$PARENT" \
    || die "Setup-Handbuch (PDF) nicht baubar -- Release-Blocker"
mkdir -p "$DEST/handbuch"
cp "$PARENT/gnos-handbuch-setup-linux-$VERSION.pdf" "$DEST/handbuch/"

rm -f "$TARBALL"
tar -C "$(dirname "$DEST")" -czf "$TARBALL" "$(basename "$DEST")"

# Standard-Windows-ZIP aus dem bereits sauberen Installationsverzeichnis
# und windows/ ohne portable/ bauen (kein zweiter Kopierpfad).
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/gnos-ng-zip.XXXXXX")"
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

mkdir -p "$STAGE/gnos-ng" "$STAGE/windows"
rsync -a "$DEST/" "$STAGE/gnos-ng/"
rm -f "$STAGE/gnos-ng/handbuch/"*.pdf
cp "$PARENT/gnos-handbuch-setup-windows-$VERSION.pdf" "$STAGE/gnos-ng/handbuch/"
rsync -a \
    --exclude 'portable' \
    --exclude-from="$HERE/packaging/package_excludes.txt" \
    "$HERE/windows/" "$STAGE/windows/"

# Symbol der Desktop-Verknuepfung fuer das Windows-ZIP erzeugen (liegt nicht
# im Repository).  Ohne Pillow entfaellt es; das ZIP bleibt brauchbar.
mkdir -p "$STAGE/windows"
if ! python3 "$HERE/packaging/make_icon.py" "$STAGE/windows/gnos-ng.ico"; then
    rm -f "$STAGE/windows/gnos-ng.ico"
    printf 'WARNUNG: Symbol nicht erzeugt (Pillow fehlt?) -- Verknuepfung ohne eigenes Symbol\n' >&2
fi

rm -f "$ZIP"
if command -v zip >/dev/null 2>&1; then
    ( cd "$STAGE" && zip -q -r -9 "$ZIP" gnos-ng windows )
else
    python3 - "$STAGE" "$ZIP" <<'PY'
import os
import sys
import zipfile

stage, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for top in ("gnos-ng", "windows"):
        for root, dirs, files in os.walk(os.path.join(stage, top)):
            dirs.sort()
            files.sort()
            rel = os.path.relpath(root, stage)
            z.write(root, rel)
            for name in files:
                z.write(os.path.join(root, name), os.path.join(rel, name))
PY
fi

# Selbsttest: keine Agentendateien, kein Git/AGENTS.md/instances, richtiger
# Aufbau des ZIP.  Bei einem Verstoss bleibt der Exit-Code ungleich 0.
python3 - "$TARBALL" "$ZIP" <<'PY'
import sys
import tarfile
import zipfile

tarball, zip_path = sys.argv[1], sys.argv[2]
bad = []


def forbidden(name):
    low = name.lower()
    return (
        "opencode" in low
        or ".claude" in low
        or "/.git/" in low
        or low.startswith(".git/")
        or low.endswith("/.git")
        or low == ".git"
        or low.endswith("/agents.md")
        or "__pycache__" in low
        or "/instances/" in low
        or low.endswith("/instances")
        or low == "instances"
    )


with tarfile.open(tarball, "r:gz") as tar:
    tar_names = tar.getnames()
with zipfile.ZipFile(zip_path) as archive:
    zip_names = archive.namelist()

for name in tar_names:
    if forbidden(name):
        bad.append(f"Tarball: {name}")
for name in zip_names:
    if forbidden(name):
        bad.append(f"ZIP: {name}")
    top = name.split("/", 1)[0]
    if top not in ("gnos-ng", "windows"):
        bad.append(f"ZIP: unerwarteter Pfad {name}")

for required in ("gnos-ng/gnos_ng/__init__.py", "windows/setup.ps1"):
    if required not in zip_names:
        bad.append(f"ZIP: {required} fehlt")
if any(name == "windows/portable" or name.startswith("windows/portable/")
       for name in zip_names):
    bad.append("ZIP: windows/portable ist enthalten")

if bad:
    for entry in bad:
        print(f"  VERSTOSS  {entry}", file=sys.stderr)
    sys.exit(1)
print("Selbsttest: Tarball und ZIP enthalten keine verbotenen Eintraege.")
PY

echo "Installationsverzeichnis: $DEST"
echo "Tarball:                  $TARBALL"
echo "Windows-ZIP:              $ZIP"
echo "Version:                  $VERSION"
du -sh "$DEST" "$TARBALL" "$ZIP"

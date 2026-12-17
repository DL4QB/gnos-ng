#!/usr/bin/env bash
# Baut das vollstaendig portable Windows-Paket (ZIP).
#
# Enthalten: gnos-ng, Python 3.12 embeddable, Textual, Mercury, Direwolf,
#            Setup.exe und gnos-ng.exe (native Launcher).
#
# Aufruf:
#   windows/portable/build_portable.sh
#   OUT=/pfad/paket.zip windows/portable/build_portable.sh
#   OUT_DIR=/pfad windows/portable/build_portable.sh
#
# Ausgabe: <out>/gnos-ng-windows-portable-<version>.zip.  <out> ist wie bei
# tools/build_install_package.sh standardmaessig im Elternordner des
# Projekts (/home/USER/gnos) und mit OUT_DIR umstellbar.
# OUT ueberschreibt weiterhin den vollstaendigen Dateinamen.
# Handbuch-PDFs werden bei diesem Paketbau nicht erzeugt.
#
# Voraussetzungen auf dem Build-Rechner:
#   - Linux x86_64 (oder ein System, auf dem Zig laeuft)
#   - curl, unzip, zip, rsync, python3 mit pip
#   - Internetzugang fuer Python, Mercury, Direwolf, Zig und PyPI
#
# Cache (Downloads, Zig, Wheels): $HOME/.cache/gnos-ng-portable
# Mit KEEP=1 bleibt das temporaere Build-Verzeichnis erhalten.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PARENT="$(dirname "$ROOT")"
VERSION="$(cd "$ROOT" && python3 -c 'import gnos_ng; print(gnos_ng.__version__)')"

PY_VERSION="${PY_VERSION:-3.12.10}"
MERCURY_VERSION="${MERCURY_VERSION:-1.9.24}"
TEXTUAL_VERSION="${TEXTUAL_VERSION:-2.1.2}"
ZIG_VERSION="${ZIG_VERSION:-0.13.0}"

PY_URL="https://www.python.org/ftp/python/$PY_VERSION/python-$PY_VERSION-embed-amd64.zip"
# SHA-256 aus dem SPDX-Dokument des CPython-Release.
PY_SHA256="${GNOS_PY_SHA256:-4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3}"
MERCURY_FILE="mercury-$MERCURY_VERSION-w64-1b13fab1.zip"
MERCURY_URL="https://github.com/Rhizomatica/mercury/releases/download/v$MERCURY_VERSION/$MERCURY_FILE"
MERCURY_SHA256="7b7951ba83a300716b60f271d81688e2db2bf47a81494048f17d5ca583e254d4"
ZIG_SHA256="${GNOS_ZIG_SHA256:-d45312e61ebcc48032b77bc4cf7fd6915c11fa16e4aad116b66c9468211230ea}"
# Direwolf (AX.25-Modem, GPL-2.0); gleiche Version wie in setup-common.ps1
DIREWOLF_VERSION="1.8.1"
DIREWOLF_FILE="direwolf-1.8.1-a231971_x86_64.zip"
DIREWOLF_URL="https://github.com/wb2osz/direwolf/releases/download/$DIREWOLF_VERSION/$DIREWOLF_FILE"
DIREWOLF_SHA256="5389257646882f8c86cf598c1d403fd3400fa915ca70b1843cd61cc43656a1fa"
ZIG_URL="https://ziglang.org/download/$ZIG_VERSION/zig-linux-x86_64-$ZIG_VERSION.tar.xz"

CACHE="${CACHE:-$HOME/.cache/gnos-ng-portable}"
BUILD="${BUILD_DIR:-$(mktemp -d /tmp/gnos-portable.XXXXXX)}"
OUT_DIR="${OUT_DIR:-$PARENT}"
OUT="${OUT:-$OUT_DIR/gnos-ng-windows-portable-$VERSION.zip}"
DEST="$BUILD/gnos-ng"

mkdir -p "$CACHE" "$BUILD" "$OUT_DIR"
if [ "${KEEP:-0}" != "1" ]; then
    trap 'rm -rf "$BUILD"' EXIT
fi

say() { printf '==> %s\n' "$*"; }
die() { printf 'FEHLER: %s\n' "$*" >&2; exit 1; }

fetch() {
    local url="$1" file="$2" sha="${3:-}"
    if [ ! -s "$file" ]; then
        say "Lade $(basename "$file")"
        curl -fSL --retry 3 -o "$file.part" "$url"
        mv "$file.part" "$file"
    fi
    if [ -n "$sha" ]; then
        local got
        got="$(sha256sum "$file" | awk '{print $1}')"
        [ "$got" = "$sha" ] || die "SHA-256 falsch fuer $(basename "$file")"
    fi
}

# ---------------------------------------------------------------- Werkzeuge
command -v curl >/dev/null || die "curl fehlt"
command -v unzip >/dev/null || die "unzip fehlt"
command -v zip >/dev/null || die "zip fehlt"
command -v rsync >/dev/null || die "rsync fehlt"
python3 -m pip --version >/dev/null 2>&1 || die "python3 mit pip fehlt"

ZIG="$(command -v zig || true)"
if [ -z "$ZIG" ]; then
    fetch "$ZIG_URL" "$CACHE/zig-$ZIG_VERSION.tar.xz" "$ZIG_SHA256"
    say "Entpacke Zig $ZIG_VERSION"
    tar -C "$BUILD" -xf "$CACHE/zig-$ZIG_VERSION.tar.xz"
    ZIG="$BUILD/zig-linux-x86_64-$ZIG_VERSION/zig"
fi
[ -x "$ZIG" ] || die "Zig nicht gefunden"

# ---------------------------------------------------------------- Laufzeit
say "Python $PY_VERSION"
fetch "$PY_URL" "$CACHE/python-$PY_VERSION-embed-amd64.zip" "$PY_SHA256"
rm -rf "$DEST"
mkdir -p "$DEST"
unzip -q "$CACHE/python-$PY_VERSION-embed-amd64.zip" -d "$DEST/python"

PTH="$(find "$DEST/python" -maxdepth 1 -name 'python*._pth' | head -n 1)"
[ -n "$PTH" ] || die "python*._pth fehlt"
STDLIB_ZIP="$(basename "${PTH%._pth}.zip")"
printf '%s\n.\n..\nLib\\site-packages\nimport site\n' "$STDLIB_ZIP" > "$PTH"
mkdir -p "$DEST/python/Lib/site-packages"

say "Mercury $MERCURY_VERSION"
fetch "$MERCURY_URL" "$CACHE/$MERCURY_FILE" "$MERCURY_SHA256"
unzip -q "$CACHE/$MERCURY_FILE" -d "$DEST/mercury"
MERC_DIR="$(find "$DEST/mercury" -name mercury.exe -printf '%h\n' | head -n 1)"
[ -n "$MERC_DIR" ] || die "mercury.exe fehlt"
if [ "$MERC_DIR" != "$DEST/mercury" ]; then
    shopt -s dotglob
    mv "$MERC_DIR"/* "$DEST/mercury/"
    rmdir "$MERC_DIR"
    shopt -u dotglob
fi
[ -f "$DEST/mercury/mercury.exe" ] || die "mercury.exe fehlt"

say "Direwolf $DIREWOLF_VERSION"
fetch "$DIREWOLF_URL" "$CACHE/$DIREWOLF_FILE" "$DIREWOLF_SHA256"
unzip -q "$CACHE/$DIREWOLF_FILE" -d "$DEST/direwolf"
DW_DIR="$(find "$DEST/direwolf" -name direwolf.exe -printf '%h\n' | head -n 1)"
[ -n "$DW_DIR" ] || die "direwolf.exe fehlt"
if [ "$DW_DIR" != "$DEST/direwolf" ]; then
    shopt -s dotglob
    mv "$DW_DIR"/* "$DEST/direwolf/"
    rmdir "$DW_DIR"
    shopt -u dotglob
fi

say "Textual $TEXTUAL_VERSION"
WHEELS="$CACHE/wheels-$TEXTUAL_VERSION"
mkdir -p "$WHEELS"
VERIFIED_WHEELS="$BUILD/verified-wheels"
if ! python3 -m pip download --require-hashes --only-binary=:all: \
    --no-index --find-links "$WHEELS" --dest "$VERIFIED_WHEELS" \
    -r "$HERE/requirements-portable.txt" >/dev/null; then
    python3 -m pip download --require-hashes --only-binary=:all: \
        --dest "$VERIFIED_WHEELS" -r "$HERE/requirements-portable.txt" >/dev/null
fi
for wheel in "$VERIFIED_WHEELS"/*.whl; do
    cp "$wheel" "$WHEELS/"
    unzip -q -o "$wheel" -d "$DEST/python/Lib/site-packages"
done

# ---------------------------------------------------------------- Projekt
say "Kopiere gnos-ng $VERSION"
# Gemeinsame Ausschlussliste mit tools/build_install_package.sh: keine
# Agentendateien, kein AGENTS.md, kein Git, keine Laufzeitdaten.
rsync -a \
    --exclude-from="$ROOT/packaging/package_excludes.txt" \
    --exclude 'packaging' \
    --exclude 'tests' \
    --exclude 'tools' \
    --exclude 'windows/portable' \
    "$ROOT/" "$DEST/"

cp "$HERE/BITTE-ZUERST-LESEN.txt" "$DEST/BITTE-ZUERST-LESEN.txt"
# Setup-Handbuch (PDF) gehoert zu jedem Paket; ohne PDF kein Paket
# (Release-Blocker, AGENTS.md "Setup-Handbuecher").
say "Setup-Handbuch (PDF)"
"$ROOT/packaging/ensure_setup_pdfs.sh" "$OUT_DIR" \
    || die "Setup-Handbuch (PDF) nicht baubar -- Release-Blocker"
mkdir -p "$DEST/handbuch"
cp "$OUT_DIR/gnos-handbuch-setup-windows-$VERSION.pdf" "$DEST/handbuch/"
mkdir -p "$DEST/var"
touch "$DEST/var/.keep"
rm -f "$DEST/mercury/mercury-ui.exe"

# ---------------------------------------------------------------- Symbol
# Terminal-Symbol fuer die Desktop-Verknuepfung.  Es wird beim Bau erzeugt
# und liegt nicht im Repository; ohne Pillow entfaellt es (die Verknuepfung
# nutzt dann das Launcher-Symbol).
say "Erzeuge Symbol windows/gnos-ng.ico"
mkdir -p "$DEST/windows"
if ! python3 "$ROOT/packaging/make_icon.py" "$DEST/windows/gnos-ng.ico"; then
    rm -f "$DEST/windows/gnos-ng.ico"
    printf 'WARNUNG: Symbol nicht erzeugt (Pillow fehlt?) -- Verknuepfung ohne eigenes Symbol\n' >&2
fi

# ---------------------------------------------------------------- Launcher
say "Baue Setup.exe und gnos-ng.exe"
"$ZIG" cc -target x86_64-windows-gnu -O2 -s \
    -Wl,--subsystem,windows \
    -o "$DEST/gnos-ng.exe" "$HERE/launcher/gnos-ng.c" -lws2_32 -luser32 -lshell32
"$ZIG" cc -target x86_64-windows-gnu -O2 -s \
    -municode -Wl,--subsystem,windows \
    -o "$DEST/Setup.exe" "$HERE/launcher/setup.c" -luser32 -lshell32

# ---------------------------------------------------------------- ZIP
say "Erzeuge ZIP"
rm -f "$OUT"
( cd "$BUILD" && zip -q -r -9 "$OUT" gnos-ng )
unzip -tq "$OUT" >/dev/null || die "ZIP ist beschaedigt"

# Selbsttest: keine Agentendateien, kein AGENTS.md/Git/Laufzeitdaten im ZIP.
say "Pruefe ZIP auf verbotene Eintraege"
python3 - "$OUT" <<'PY'
import sys
import zipfile

bad = []
with zipfile.ZipFile(sys.argv[1]) as archive:
    names = archive.namelist()
    if "gnos-ng/mercury/mercury.exe" not in names:
        bad.append("gnos-ng/mercury/mercury.exe")
    for name in names:
        low = name.lower().replace("\\", "/")
        if low.split("/")[-1] == "mercury-ui.exe":
            bad.append(name)
        # python/, mercury/ (ohne mercury-ui.exe) und direwolf/ sind
        # mitgelieferte Fremddateien; geprueft wird der Projektteil.
        if low.startswith(("gnos-ng/python/", "gnos-ng/mercury/",
                           "gnos-ng/direwolf/")):
            continue
        parts = low.split("/")
        if ("opencode" in low or "/.claude/" in "/" + low
                or low.endswith("/agents.md") or low == "agents.md"
                or "__pycache__" in parts or low.endswith(".pyc")
                or ".git" in parts or "instances" in parts
                or low.startswith("gnos-ng/vendor/")):
            bad.append(name)
if bad:
    for entry in bad:
        print(f"  VERSTOSS  {entry}", file=sys.stderr)
    sys.exit(1)
print("Selbsttest: ZIP enthaelt keine verbotenen Eintraege.")
PY

echo
echo "Portables Windows-Paket: $OUT"
echo "Version:                  $VERSION"
echo "Python:                   $PY_VERSION"
echo "Mercury:                  $MERCURY_VERSION"
echo "Direwolf:                 $DIREWOLF_VERSION"
echo "Textual:                  $TEXTUAL_VERSION"
echo "Zig:                      $ZIG_VERSION"
sha256sum "$OUT"
du -h "$OUT"

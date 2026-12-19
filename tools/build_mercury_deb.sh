#!/usr/bin/env bash
# Baut aus vendor/mercury/mercury ein installierbares .deb.
# Aufruf: tools/build_mercury_deb.sh [zielverzeichnis]
set -eu

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$HERE/vendor/mercury/mercury"
LICENSE="$HERE/vendor/mercury/LICENSE"
OUT="${1:-$HERE/vendor}"
VERSION="1.9.24+gitf77adfb-1"
ARCH="$(dpkg --print-architecture)"
NAME="mercury_${VERSION}_${ARCH}.deb"

[ -x "$SRC" ] || { echo "Binary fehlt: $SRC" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/pkg"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/doc/mercury" \
         "$PKG/usr/share/man/man1" "$PKG/etc/mercury" "$PKG/usr/local/lib"

install -m 0755 "$SRC" "$PKG/usr/bin/mercury"
if [ -f "$HERE/vendor/lib/libhamlib.so.4.0.6" ]; then
    install -m 0755 "$HERE/vendor/lib/libhamlib.so.4.0.6" \
        "$PKG/usr/local/lib/libhamlib.so.4.0.6"
    ln -sf libhamlib.so.4.0.6 "$PKG/usr/local/lib/libhamlib.so.4"
    install -m 0644 "$HERE/vendor/lib/COPYING.LIB" \
        "$PKG/usr/share/doc/mercury/COPYING.LIB.hamlib"
fi
install -m 0644 "$LICENSE" "$PKG/usr/share/doc/mercury/copyright"
if [ -f "$HERE/vendor/mercury/mercury.1" ]; then
    install -m 0644 "$HERE/vendor/mercury/mercury.1" "$PKG/usr/share/man/man1/mercury.1"
    gzip -9n "$PKG/usr/share/man/man1/mercury.1"
fi
if [ -f "$HERE/vendor/mercury/mercury.ini.example" ]; then
    install -m 0644 "$HERE/vendor/mercury/mercury.ini.example" \
        "$PKG/etc/mercury/mercury.ini.example"
fi

cat > "$PKG/DEBIAN/control" <<EOF
Package: mercury
Version: $VERSION
Section: comm
Priority: optional
Architecture: $ARCH
Maintainer: gnos-ng portable build
Depends: libc6, libpulse0, libasound2t64 | libasound2,
 libsndfile1, libusb-1.0-0, libx11-6, libsystemd0
Description: HF modem for store-and-forward communication
 Mercury provides ARQ and broadcast data links over HF radio and a
 VARA-compatible TCP TNC interface. This package is built from the
 Rhizomatica Mercury source at commit f77adfb (version 1.9.24) for the
 portable gnos-ng directory.
EOF

cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
ldconfig
exit 0
EOF
chmod 0755 "$PKG/DEBIAN/postinst"

cat > "$PKG/DEBIAN/conffiles" <<EOF
/etc/mercury/mercury.ini.example
EOF

dpkg-deb --build --root-owner-group "$PKG" "$OUT/$NAME" >/dev/null
echo "$OUT/$NAME"

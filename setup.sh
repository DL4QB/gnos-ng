#!/usr/bin/env bash
# gnos-ng setup (Debian 13 / Raspberry Pi OS, arm64/amd64).
#
# MeshCom client with mail (default): no radio, only MeshCom; mail goes via
# the DB0SEP BBS (DB0SEP-2 via node DB0SEP-12).
# Full installation: installs Mercury from the official HERMES apt
# repository, sets up rigctld, detects sound card and CAT interface.
# Radio ports: hf (Mercury, default), vhf (Direwolf/AX.25), both (two
# radios) or auto (one radio for HF and VHF, modem = auto via rigctld).
#
# Usage:
#   ./setup.sh                       # interactive
#   ./setup.sh --callsign DL1ABC-1 --node-ip 192.168.1.50 --node-call DL1ABC-12 --yes
#   ./setup.sh --full --serial /dev/ttyUSB0 --audio plughw:CARD=CODEC,DEV=0
#
# Then start with: ./start.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CALL=""
SERIAL=""
NO_CAT=no            # yes: no CAT cable (serial PTT or VOX)
PTT_VOX=no
SERIAL_BAUD="19200"
RIG_MODEL="3070"      # Hamlib-Modell, Default: Icom IC-7100
RIG_MODEL_GIVEN=no
AUDIO=""
PTT_TEST=yes
ASSUME_YES=no
CHECK_ONLY=no
TEXTUAL=ask
MESH_ONLY=ask         # ask | yes | no: MeshCom only (no radio/Mercury)
HAMNET=ask            # ask | yes | no: port "hamnet" to the central station (KISS/TCP)
HAMNET_ONLY=no        # yes: no radio, only HAMNET (and MeshCom if wanted)
HAMNET_HOST="dl4qb.ikev2.hamnet.cloud"   # central station (CSL) in HAMNET
HAMNET_PORT="8093"
HAMNET_KEY=""         # secret key from the sysop of the central station
PORTS=ask             # ask | hf | vhf | both | auto: radio ports (full only)
AX25_BAUD=ask         # ask | 1200 | 2400: AX.25 speed of Direwolf (always with FX.25)
MONITOR=ask           # ask | yes | no: log below the divider (ask = yes)
MESH_IP=""            # IP of YOUR MeshCom node (EXTUDP)
MESH_CALL=""          # callsign of YOUR MeshCom node, e.g. DF4QB-1
MESH_PORT=""          # local UDP receive port for MeshCom node (default 1799)
BBS_CALL="DB0SEP-2"   # BBS / mail server (mailforwarder)
BBS_HF="DL4QB-2"      # HF callsign of the BBS (mailforwarder_hf)
BBS_NODE="DB0SEP-12"  # MeshCom node of the BBS (mailforwarder_node)
BBS_ALL=ask           # ask | yes | no: all mail via the BBS
BBS_CALL_GIVEN=no
BBS_HF_GIVEN=no
BBS_NODE_GIVEN=no
WEB=ask               # ask | no | local | lan: web interface in the browser
DW_PTT_DEV=""         # Direwolf PTT serial device (vhf/both without CAT or second radio)
DW_PTT_LINE="RTS"     # Direwolf PTT line: RTS | DTR
CM108_HID=""          # Digirig Lite/CM108: hidraw node for GPIO PTT (no CAT cable)
CM108_GPIO=""         # CM108 GPIO line (Digirig Lite: 3)
CM108_CARD=""         # ALSA card of the CM108 interface (e.g. "Device")
CM108_NAME=""         # product name of the CM108 interface (e.g. "Digirig Lite")
CM108_WRITABLE=no     # yes: the hidraw node is writable by the current user
CM108_ID=""           # USB id of the CM108 interface (Digirig Lite: 0d8c:0012)
CM108_USB=""          # USB bus path of the interface (stable, hidraw numbers change)
CM108_IS_DIGIRIG=no   # yes: id 0d8c:0012 -> preselected/automatic
UPGRADE_MODE=ask      # ask | yes | no: upgrade existing installation
UPGRADE_TARGET=""     # explicit target directory for --upgrade PFAD
SERVICE_MODE=no       # yes | no: install and enable systemd service (gnos-ng.service)

usage() {
    cat <<'EOF'
Options:
  --callsign CALL     your callsign with SSID, e.g. DL1ABC-1
  --meshcom-client    MeshCom only: no radio, Mercury, rigctld or PTT test
                      (same full screen as with radio)
  --mesh-only         same as --meshcom-client
  --full              full installation with radio and Mercury
  --hamnet-only       no radio: connect to the central station over HAMNET
                      (TCP/IP), MeshCom optional
  --hamnet            add a HAMNET port (also with radio); --no-hamnet: none
  --hamnet-host HOST  central station (default dl4qb.ikev2.hamnet.cloud)
  --hamnet-port PORT  its TCP port (default 8093)
  --hamnet-key KEY    HAMNET key from the sysop of the central station
  --with-radio        same as --full
  --ax25-baud BAUD    AX.25 speed for Direwolf: 2400 (QPSK, default) or 1200
                      (AFSK); both stations need the same; both with FX.25
  --ports MODE        radio ports: hf (Mercury, default), vhf (Direwolf),
                      both (two radios) or auto (one radio, CAT chooses)
  --node-ip IP        IP of YOUR MeshCom node (EXTUDP)
  --node-call CALL    callsign of YOUR MeshCom node, e.g. DF4QB-1
  --node-port PORT    local UDP receive port for MeshCom (default 1799)
  --web               web interface in the browser, only on this computer
  --web-lan           web interface also in the home network (LAN)
  --no-web            no web interface
  --monitor           MeshCom client: show the log below the divider
  --no-monitor        MeshCom client: no log (default)
  --serial DEVICE     CAT interface, e.g. /dev/ttyUSB0 (full only)
  --baud BAUD         CAT baud rate (default 19200)
  --rig-model NUM     Hamlib model number (default 3070 = IC-7100)
                      examples: 2037 Kenwood TS-590SG, 1035 Yaesu FT-991
  --audio DEVICE      ALSA device, e.g. plughw:CARD=CODEC,DEV=0
  --ptt-test          PTT test at the end (default, transmits 1 second)
  --skip-ptt-test     skip the PTT test (no transmission)
  --yes               answer questions with the default
  --upgrade [PATH]    upgrade an existing installation keeping config and data
                      (optional target path); without --upgrade, setup performs
                      a fresh installation from scratch
  --fresh             skip upgrade detection and run a fresh setup from scratch
                      (backs up ~/.config/gnos-ng, ~/.local/share/gnos-ng,
                      ~/.local/state/gnos-ng and ~/.cache/gnos-ng to .bak and
                      clears active folders; use --upgrade <folder> to keep an
                      existing installation)
  --service           set up, enable, and start gnos-ng as a systemd service (with tmux)
  --no-service        do not install a systemd service (default)
  --with-textual      install the modern Textual UI (default: ask)
  --skip-textual      do not install Textual (curses stays)
  --check-only        only check the requirements, install nothing
  -h, --help          this help

Expert options (normally not needed):
  --bbs CALL          BBS / mail server (default DB0SEP-2)
  --bbs-hf CALL       HF callsign of the BBS (default DL4QB-2)
  --bbs-node CALL     MeshCom node of the BBS (default DB0SEP-12)
  --no-bbs            do not send all mail via the BBS
EOF
}

ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --callsign) CALL="${2:-}"; shift 2 ;;
        --serial) SERIAL="${2:-}"; shift 2 ;;
        --baud) SERIAL_BAUD="${2:-}"; shift 2 ;;
        --rig-model) RIG_MODEL="${2:-}"; RIG_MODEL_GIVEN=yes; shift 2 ;;
        --audio) AUDIO="${2:-}"; shift 2 ;;
        --ptt-test) PTT_TEST=yes; shift ;;
        --skip-ptt-test) PTT_TEST=no; shift ;;
        --yes|-y) ASSUME_YES=yes; shift ;;
        --upgrade)
            UPGRADE_MODE=yes
            if [ $# -ge 2 ] && [[ "${2:-}" != -* ]]; then
                UPGRADE_TARGET="$2"
                shift 2
            else
                shift
            fi
            ;;
        --fresh) UPGRADE_MODE=no; shift ;;
        --service|--systemd) SERVICE_MODE=yes; shift ;;
        --no-service) SERVICE_MODE=no; shift ;;
        --with-textual) TEXTUAL=yes; shift ;;
        --skip-textual) TEXTUAL=no; shift ;;
        --check-only) CHECK_ONLY=yes; shift ;;
        --mesh-only|--meshcom-client) MESH_ONLY=yes; shift ;;
        --with-radio|--full) MESH_ONLY=no; shift ;;
        --hamnet-only) HAMNET_ONLY=yes; HAMNET=yes; MESH_ONLY=yes; shift ;;
        --hamnet) HAMNET=yes; shift ;;
        --no-hamnet) HAMNET=no; shift ;;
        --hamnet-host) HAMNET_HOST="${2:-}"; shift 2 ;;
        --hamnet-port) HAMNET_PORT="${2:-}"; shift 2 ;;
        --hamnet-key) HAMNET_KEY="${2:-}"; shift 2 ;;
        --ports) PORTS="${2:-}"; shift 2 ;;
        --ax25-baud) AX25_BAUD="${2:-}"; shift 2 ;;
        --monitor) MONITOR=yes; shift ;;
        --no-monitor) MONITOR=no; shift ;;
        --node-ip) MESH_IP="${2:-}"; shift 2 ;;
        --node-call) MESH_CALL="${2:-}"; shift 2 ;;
        --node-port) MESH_PORT="${2:-}"; shift 2 ;;
        --bbs) BBS_CALL="${2:-}"; BBS_ALL=yes; BBS_CALL_GIVEN=yes; shift 2 ;;
        --bbs-hf) BBS_HF="${2:-}"; BBS_HF_GIVEN=yes; shift 2 ;;
        --bbs-node) BBS_NODE="${2:-}"; BBS_NODE_GIVEN=yes; shift 2 ;;
        --no-bbs) BBS_ALL=no; shift ;;
        --web) WEB=local; shift ;;
        --web-lan) WEB=lan; shift ;;
        --no-web) WEB=no; shift ;;
        --mesh-or-full) [ "${2:-}" = mesh ] && MESH_ONLY=yes || MESH_ONLY=no; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
    esac
done

case "$PORTS" in
    ask|hf|vhf|both|auto) ;;
    *) echo "Unknown radio ports mode: $PORTS (use hf, vhf, both or auto)" >&2; exit 1 ;;
esac

# apt output only into the debug log; on failure show its end
apt_quiet() {
    echo "  $SUDO apt-get $* ..."
    if ! $SUDO apt-get "$@" </dev/null >>"$SETUP_LOG" 2>&1; then
        tail -n 15 "$SETUP_LOG" >&2
        return 1
    fi
}
say()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -eq 0 ]; then
    die "Please run as a normal user (sudo is asked when needed)."
fi
SUDO="sudo"

# Debug log: everything the setup shows and chooses (send it when asking for
# help).
SETUP_LOG="$HERE/setup-debug.log"
if [ "$CHECK_ONLY" != yes ] && touch "$SETUP_LOG" 2>/dev/null; then
    exec > >(tee -a "$SETUP_LOG") 2>&1
fi
dbg() { [ "$CHECK_ONLY" = yes ] || printf '%s  %s\n' "$(date '+%F %T')" "$*" >>"$SETUP_LOG" 2>/dev/null || true; }
dbg_cmd() { dbg "---- $*"; [ "$CHECK_ONLY" = yes ] || "$@" >>"$SETUP_LOG" 2>&1 || true; }

# Funkgeraet per CAT umstellen (Betreiber 10.12.2026): UKW/UHF auf FM-D mit
# dem breitesten Filter, mit --hf Kurzwelle auf USB-D mit mind. 3 kHz.
# Aufruf des kleinen CLI; Fehler sind nie fatal, die Zeile erscheint auf dem
# Bildschirm und im Debug-Log.
run_packet_fm() {  # run_packet_fm [--hf] --rig HOST:PORT | --civ SPEC
    [ "$CHECK_ONLY" = yes ] && return 0
    # Im Setup-Test nie ein echtes Funkgeraet anfassen.
    [ -n "${GNOS_SETUP_TEST:-}" ] && return 0
    [ $# -gt 0 ] || return 0
    local out
    out="$( (cd "$HERE" && python3 -m gnos_ng.rigmode "$@") 2>&1 )" || true
    [ -z "$out" ] || echo "  $out"
    dbg "radio CAT ($*): $out"
}

# Upgrade: rig/civ und modem aus der bestehenden gnos.ini lesen und bei
# AX.25-UKW mit CAT das Geraet auf FM-D/breitesten Filter stellen.  Liesst
# wie ini_value (configparser, utf-8-sig), ist aber vor dem Upgrade-Block
# definiert.
apply_upgrade_packet_fm() {  # apply_upgrade_packet_fm <ini_path>
    [ "$CHECK_ONLY" = yes ] && return 0
    local ini="$1" spec=""
    [ -n "$ini" ] && [ -f "$ini" ] || return 0
    spec="$(python3 - "$ini" <<'PY'
import configparser, sys
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read(sys.argv[1], encoding="utf-8-sig")
spec = ""
for name in [n.strip() for n in cp.get("ports", "active", fallback="").split(",")
             if n.strip()]:
    sec = "port:%s" % name
    if not cp.has_section(sec):
        continue
    if cp.get(sec, "modem", fallback="").strip().lower() not in ("direwolf", "ax25", "auto"):
        continue
    civ = cp.get(sec, "civ", fallback="").strip()
    rig = cp.get(sec, "rig", fallback="").strip()
    if civ:
        spec = "--civ " + civ
    elif rig:
        spec = "--rig " + rig
    if spec:
        break
print(spec)
PY
)"
    [ -n "$spec" ] || return 0
    run_packet_fm $spec
}

# Upgrade: Kurzwelle auf USB-D mit mind. 3 kHz Filter stellen (Betreiber
# 10.12.2026).  CAT-Daten (rigctld-Adresse bzw. civ) kommen aus der
# bestehenden gnos.ini (Port mit Modem mercury/auto) oder aus der Mercury-INI
# ([ptt] device bei method = hamlib).  Fehler sind nie fatal.
apply_upgrade_hf_usb_data() {  # apply_upgrade_hf_usb_data <ini_path>
    [ "$CHECK_ONLY" = yes ] && return 0
    local ini="$1" mconf="" spec=""
    [ -n "$ini" ] && [ -f "$ini" ] || return 0
    for cand in "$HOME/.config/mercury/mercury-gnos.ini" \
                "$HOME/.config/mercury/mercury.ini"; do
        [ -f "$cand" ] && mconf="$cand" && break
    done
    spec="$(python3 - "$ini" "${mconf:-}" <<'PY'
import configparser, os, sys
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read(sys.argv[1], encoding="utf-8-sig")
spec = ""
for name in [n.strip() for n in cp.get("ports", "active", fallback="").split(",")
             if n.strip()]:
    sec = "port:%s" % name
    if not cp.has_section(sec):
        continue
    if cp.get(sec, "modem", fallback="").strip().lower() not in ("mercury", "auto"):
        continue
    civ = cp.get(sec, "civ", fallback="").strip()
    rig = cp.get(sec, "rig", fallback="").strip()
    if civ:
        spec = "--civ " + civ
    elif rig:
        spec = "--rig " + rig
    if spec:
        break
# alte Kompatibilitaet ([mercury] ohne [ports] active): rigctld aus der Mercury-INI.
# Mit [ports] active zaehlen nur die Ports (kein KW-Port = kein Funkgeraet anfassen).
if (not spec and not cp.get("ports", "active", fallback="").strip()
        and len(sys.argv) > 2 and sys.argv[2] and os.path.isfile(sys.argv[2])):
    mp = configparser.ConfigParser(interpolation=None, strict=False)
    mp.read(sys.argv[2], encoding="utf-8-sig")
    if mp.get("ptt", "method", fallback="").strip().lower() == "hamlib":
        dev = mp.get("ptt", "device", fallback="").strip()
        if dev:
            spec = "--rig " + dev
print(spec)
PY
)"
    [ -n "$spec" ] || return 0
    run_packet_fm --hf $spec
}

say "gnos-ng Setup"
dbg "setup started: $*"
dbg_cmd uname -a
dbg_cmd cat /etc/os-release
dbg_cmd ls -l /dev/serial/by-id
dbg_cmd arecord -l
dbg_cmd aplay -l
echo "Directory:    $HERE"
echo "System:       $(. /etc/os-release; echo "$PRETTY_NAME")"
echo "Architecture: $(dpkg --print-architecture)"

case "$(dpkg --print-architecture)" in
    arm64|amd64) ;;
    *) warn "Untested architecture. Trying anyway." ;;
esac

# ---------------------------------------------------------------- upgrade
# Erkennung und Upgrade einer bestehenden Installation (ohne Geraeteabfrage,
# PTT-Test oder Rufzeichenfrage).  Pfade ueber Umgebungsvariablen injizierbar.
read_gnos_version() {
    local init_py="$1/gnos_ng/__init__.py"
    [ -f "$init_py" ] || return 1
    python3 - "$init_py" <<'PY'
import re, sys
with open(sys.argv[1], encoding="utf-8") as f:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', f.read())
if not m:
    sys.exit(1)
print(m.group(1))
PY
}

version_le() {
    python3 - "$1" "$2" <<'PY'
import re, sys
def parse(v):
    return [int(x) for x in re.findall(r"\d+", v)]
sys.exit(0 if parse(sys.argv[1]) <= parse(sys.argv[2]) else 1)
PY
}

is_gnos_install_dir() {
    local d="$1"
    [ -d "$d" ] || return 1
    [ -f "$d/gnos_ng/__init__.py" ] && [ -f "$d/start.sh" ] || return 1
    local real_d real_here
    real_d="$(cd "$d" && pwd -P)"
    real_here="$(cd "$HERE" && pwd -P)"
    [ "$real_d" != "$real_here" ] || return 1
    read_gnos_version "$d" >/dev/null 2>&1
}

detect_existing_install() {
    local cand svc_file
    local -a candidates=()
    if [ -n "${GNOS_UPGRADE_SEARCH_DIRS:-}" ]; then
        IFS=':' read -r -a candidates <<<"$GNOS_UPGRADE_SEARCH_DIRS"
    else
        local parent_dir
        parent_dir="$(dirname "$HERE")"
        candidates+=("$PWD" "$parent_dir")
        for cand in "$parent_dir"/gnos-ng* "$parent_dir"/gnos-ng-install*; do
            [ -d "$cand" ] && candidates+=("$cand")
        done
        candidates+=("$HOME/gnos-ng")
        for cand in "$HOME"/gnos/*/gnos-ng-install; do
            [ -d "$cand" ] && candidates+=("$cand")
        done
        for svc_file in "${GNOS_SERVICE_FILE:-/etc/systemd/system/gnos-ng.service}" "$HOME/.config/systemd/user/gnos-ng.service"; do
            if [ -r "$svc_file" ]; then
                local wd es
                wd="$(grep -E '^WorkingDirectory=' "$svc_file" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d ' "\r')"
                es="$(grep -E '^ExecStart=' "$svc_file" 2>/dev/null | head -n1 | cut -d= -f2- | awk '{print $1}' | tr -d '"\r')"
                [ -n "$wd" ] && candidates+=("$wd")
                [ -n "$es" ] && candidates+=("$(dirname "$es")")
            fi
        done
    fi
    # Auswahl mit dem Erkenner aus dem neuen Paket: aktive Version laut
    # Selbst-Update (install.json), aufgehobene/fehlgeschlagene Versionsordner
    # ausgeschlossen, nie raten.  Ergebnis: Pfad auf stdout (0), nichts
    # gefunden (1); nicht eindeutig oder Fehlbedienung -> Abbruch mit Hinweis.
    locate_install "${candidates[@]}"
}

# Prueft Kandidaten mit gnos_ng/updater/locate.py.  Gibt den Ordner aus
# oder bricht mit klarer Meldung ab (nicht eindeutig, Fehlbedienung).
locate_install() {
    local out rc
    local -a work_args=()
    if [ "${LOCATE_EXPLICIT:-0}" = 1 ]; then work_args+=(--explicit); fi
    if [ -z "${GNOS_UPDATE_WORK:-}" ] && [ "${GNOS_SETUP_TEST:-0}" = 1 ]; then
        work_args+=(--work "$HERE/.no-update-work")    # Tests: nie echte Daten lesen
    fi
    if [ ! -f "$HERE/gnos_ng/updater/locate.py" ]; then
        local cand
        for cand in "$@"; do
            [ -n "$cand" ] || continue
            if is_gnos_install_dir "$cand"; then (cd "$cand" && pwd -P); return 0; fi
        done
        return 1
    fi
    set +e
    out="$(python3 -I "$HERE/gnos_ng/updater/locate.py" --here "$HERE" "${work_args[@]}" -- "$@" 2>&1)"
    rc=$?
    set -e
    printf '%s\n' "---- locate (rc=$rc)" "$out" >>"$SETUP_LOG" 2>/dev/null || true
    LOCATE_JSON="$out" python3 -I - "$rc" >&2 <<'PY'
import json, os, sys
rc = int(sys.argv[1])
try:
    res = json.loads(os.environ["LOCATE_JSON"])
except ValueError:
    print("  (installation check failed: %s)" % os.environ["LOCATE_JSON"][-300:])
    sys.exit(0)
for e in res.get("excluded", []):
    print("  Skipped %s: %s" % (e["root"], e["why"]))
if rc == 2:
    print("  More than one gnos-ng installation found:")
    for i in res["installs"]:
        print("    %s  (%s, %s)" % (i["root"], i["version"], i["reason"]))
PY
    case "$rc" in
        0) LOCATE_JSON="$out" python3 -I -c 'import json,os;print(json.loads(os.environ["LOCATE_JSON"])["choice"])'; return 0 ;;
        1) return 1 ;;
        # Rueckgabe 3 = Abbruch (der Aufrufer laeuft in $(...): ein "die"
        # beendete nur die Subshell, danach liefe sonst eine Neuinstallation)
        2) printf '\033[1;31mERROR: %s\033[0m\n' "Not sure which installation to upgrade. Re-run with the folder: $0 --upgrade <folder>" >&2; return 3 ;;
        3) printf '\033[1;31mERROR: %s\033[0m\n' "$(LOCATE_JSON="$out" python3 -I -c 'import json,os;print(json.loads(os.environ["LOCATE_JSON"])["error"])')" >&2; return 3 ;;
        *) printf '\033[1;31mERROR: %s\033[0m\n' "Installation check failed (see $SETUP_LOG)." >&2; return 3 ;;
    esac
}

find_upgrade_ini() {
    local target="$1" svc_file es svc_cfg wd
    if [ -n "${GNOS_CONFIG_FILE:-}" ] && [ -f "$GNOS_CONFIG_FILE" ]; then
        echo "$GNOS_CONFIG_FILE"
        return 0
    fi
    for svc_file in "${GNOS_SERVICE_FILE:-/etc/systemd/system/gnos-ng.service}" "$HOME/.config/systemd/user/gnos-ng.service"; do
        if [ -r "$svc_file" ]; then
            es="$(grep -E '^ExecStart=' "$svc_file" 2>/dev/null | head -n1 | cut -d= -f2- || true)"
            wd="$(grep -E '^WorkingDirectory=' "$svc_file" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d ' "\r' || true)"
            if [ -n "$es" ]; then
                svc_cfg="$(python3 - "$es" "$wd" "$target" <<'PY'
import os, shlex, sys
es, wd, target = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    tokens = shlex.split(es)
except ValueError:
    tokens = es.split()
cfg = ""
for i, t in enumerate(tokens):
    if t == "--config" and i + 1 < len(tokens):
        cfg = tokens[i + 1]
        break
    if t.startswith("--config="):
        cfg = t.split("=", 1)[1]
        break
if cfg and not os.path.isabs(cfg):
    base = wd or target
    cfg = os.path.join(base, cfg)
if cfg:
    print(cfg)
PY
)"
                if [ -n "$svc_cfg" ] && [ -f "$svc_cfg" ]; then
                    echo "$svc_cfg"
                    return 0
                fi
            fi
        fi
    done
    local -a inst_inis=()
    local f
    for f in "$target"/instances/*/gnos.ini; do
        [ -f "$f" ] && inst_inis+=("$f")
    done
    if [ "${#inst_inis[@]}" -eq 1 ]; then
        echo "${inst_inis[0]}"
        return 0
    elif [ "${#inst_inis[@]}" -gt 1 ]; then
        if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
            die "Multiple instance configs found in $target/instances/. Re-run with GNOS_CONFIG_FILE=/path/to/gnos.ini $0 --upgrade $target"
        fi
        echo "Multiple instance configs found:" >&2
        local idx=1
        for f in "${inst_inis[@]}"; do
            echo "  $idx) $f" >&2
            idx=$((idx + 1))
        done
        local choice
        read -r -p "Choose config [1]: " choice
        choice="${choice:-1}"
        if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "${#inst_inis[@]}" ]; then
            echo "${inst_inis[$((choice - 1))]}"
            return 0
        fi
        die "Invalid config selection."
    fi
    if [ -f "$target/etc/gnos.ini" ]; then
        echo "$target/etc/gnos.ini"
    elif [ -f "$HOME/.config/gnos-ng/gnos.ini" ]; then
        echo "$HOME/.config/gnos-ng/gnos.ini"
    else
        echo "$HOME/.config/gnos-ng/gnos.ini"
    fi
}

backup_existing_install() {
    local target="$1" old_ver="$2"
    local datum archive parent_dir base_name
    datum="$(date +%Y%m%d-%H%M%S)-$$"
    parent_dir="$(dirname "$target")"
    base_name="$(basename "$target")"
    archive="$parent_dir/gnos-ng-vor-upgrade-${old_ver}-${datum}.tar.gz"
    (umask 077; tar -czf "$archive" --exclude='__pycache__' \
        -C "$parent_dir" "$base_name") || return 1
    echo "$archive"
}

copy_upgrade_files() {
    local src="$1" dst="$2"
    if command -v rsync >/dev/null 2>&1; then
        rsync -a \
            --exclude='/instances/' --exclude='/start.sh' --exclude='/etc/' \
            --exclude='/var/' --exclude='/*.ini' --exclude='/setup-debug.log' \
            --exclude='/gnos-desktop.sh' \
            --exclude='*.db' --exclude='*.db-*' --exclude='*.log' \
            --exclude='.git/' --exclude='__pycache__/' \
            "$src/" "$dst/"
    else
        python3 - "$src" "$dst" <<'PY'
import fnmatch, os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
top_skip_dirs = {"instances", "etc", "var"}
any_skip_dirs = {".git", "__pycache__"}
top_skip_files = {"start.sh", "setup-debug.log", "gnos-desktop.sh"}
top_skip_globs = ("*.ini",)
any_skip_globs = ("*.db", "*.db-*", "*.log")
for root, dirs, files in os.walk(src):
    rel = os.path.relpath(root, src)
    dirs[:] = [
        d for d in dirs
        if d not in any_skip_dirs and not (rel == "." and d in top_skip_dirs)
    ]
    out_dir = dst if rel == "." else os.path.join(dst, rel)
    os.makedirs(out_dir, exist_ok=True)
    for name in files:
        if rel == "." and (name in top_skip_files or any(fnmatch.fnmatch(name, g) for g in top_skip_globs)):
            continue
        if any(fnmatch.fnmatch(name, g) for g in any_skip_globs):
            continue
        shutil.copy2(os.path.join(root, name), os.path.join(out_dir, name))
PY
    fi
}

upgrade_ini_config() {
    local target="$1" ini_path="$2"
    python3 - "$ini_path" <<'PY'
import configparser, os, sys

ini_path = sys.argv[1]
if not os.path.isfile(ini_path):
    sys.exit(0)

with open(ini_path, "rb") as f:
    raw = f.read().decode("utf-8-sig")

nl = "\r\n" if "\r\n" in raw else "\n"
lines = raw.splitlines()
changed = False

# HAMNET-Port ergaenzen, falls Funk-Installation und [port:hamnet] fehlt
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read_string(nl.join(lines))
transport = cp.get("mercury", "transport", fallback="").strip().lower()
active = cp.get("ports", "active", fallback="").strip()
has_radio = (transport != "none") or bool(active)
has_hamnet = cp.has_section("port:hamnet")
hamnet_key = cp.get("port:hamnet", "secret", fallback="").strip() if has_hamnet else ""

if has_radio and not has_hamnet:
    if active:
        parts = [p.strip() for p in active.split(",") if p.strip()]
        if "hamnet" not in parts:
            parts.append("hamnet")
        new_active = ", ".join(parts)
    else:
        new_active = "hf, hamnet"
    # [ports] active aktualisieren
    updated_active = False
    in_ports = False
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_ports = (s[1:-1].strip().lower() == "ports")
        elif in_ports and not s.startswith(";") and not s.startswith("#") and "=" in s:
            if s.split("=", 1)[0].strip().lower() == "active":
                lines[i] = f"active = {new_active}"
                updated_active = True
                break
    if not updated_active:
        for i, line in enumerate(lines):
            if line.strip().lower() == "[ports]":
                lines.insert(i + 1, f"active = {new_active}")
                break
    if lines and lines[-1].strip():
        lines.append("")
    lines.extend([
        "[port:hamnet]",
        "; HAMNET: AX.25 over TCP to the central station, as if by radio",
        "modem = hamnet",
        "host = dl4qb.ikev2.hamnet.cloud",
        "kiss_port = 8093",
        "beacon_enabled = no",
    ])
    changed = True
    print("HAMNET_NO_KEY")
elif has_hamnet and not hamnet_key:
    print("HAMNET_NO_KEY")

if changed:
    out_text = nl.join(lines) + nl
    with open(ini_path, "w", encoding="utf-8") as f:
        f.write(out_text)
PY
}

run_upgrade_questions() {
    local old_ver="$1" ini_path="$2" had_web_enabled="$3"
    # setup_questions: Liste (Mindestversion, Schluessel, Aktion)
    # Neue Fragen nur fuer Funktionen, die es in der alten Version nicht gab.
    local -a setup_questions=(
        "0.38.0:web.enabled:ask_web"
    )
    local entry min_v key action
    for entry in "${setup_questions[@]}"; do
        IFS=':' read -r min_v key action <<<"$entry"
        if [ "$action" = "ask_web" ] && [ "$had_web_enabled" = "no" ]; then
            if version_le "$old_ver" "$min_v" || [ "$had_web_enabled" = "no" ]; then
                local w_en="yes" w_host="0.0.0.0"
                if [ -t 0 ] && [ "$ASSUME_YES" != yes ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
                    echo "Web interface (new): 1 = this computer only, 2 = home network (LAN) [2]"
                    local ans
                    read -r -p "Choice [2]: " ans
                    case "${ans:-2}" in
                        1) w_en="yes"; w_host="127.0.0.1" ;;
                        *) w_en="yes"; w_host="0.0.0.0" ;;
                    esac
                fi
                python3 - "$ini_path" "$w_en" "$w_host" <<'PY'
import sys
path, w_en, w_host = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, "rb") as f:
    raw = f.read().decode("utf-8-sig")
nl = "\r\n" if "\r\n" in raw else "\n"
lines = raw.splitlines()
web_start = None
web_end = None
in_web = False
found_enabled = False
found_host = False
for i, line in enumerate(lines):
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        if in_web:
            web_end = i
            break
        if s[1:-1].strip().lower() == "web":
            in_web = True
            web_start = i
            web_end = len(lines)
    elif in_web and not s.startswith(";") and not s.startswith("#") and "=" in s:
        k = s.split("=", 1)[0].strip().lower()
        if k == "enabled":
            lines[i] = f"enabled = {w_en}"
            found_enabled = True
        elif k == "host":
            lines[i] = f"host = {w_host}"
            found_host = True

if web_start is not None:
    add_lines = []
    if not found_enabled:
        add_lines.append(f"enabled = {w_en}")
    if not found_host:
        add_lines.append(f"host = {w_host}")
    if add_lines:
        at = web_end if web_end is not None else len(lines)
        while at > web_start + 1 and not lines[at - 1].strip():
            at -= 1
        lines[at:at] = add_lines
else:
    if lines and lines[-1].strip():
        lines.append("")
    lines.extend([
        "[web]",
        f"enabled = {w_en}",
        f"host = {w_host}",
    ])

with open(path, "w", encoding="utf-8") as f:
    f.write(nl.join(lines) + nl)
PY
            fi
        fi
    done
}

run_setup_migration() {
    # Nach dem Kopieren der Programmdateien und den bisherigen INI-Ergaenzungen
    # (HAMNET, Web) laeuft die Migration der NEUEN Version aus dem Zielordner,
    # damit sie deren DEFAULTS und STEPS kennt.  Bewusst ohne ``-I``: der
    # isolierte Modus entfernt das Arbeitsverzeichnis aus sys.path, ``-m``
    # faende gnos_ng im Zielordner dann nicht.  Stattdessen PYTHONPATH auf den
    # Zielordner (und kein ``-E``, das PYTHONPATH ignorieren wuerde).
    local target="$1" ini_path="$2" old_ver="$3" new_ver="$4" archive="$5"
    local mig_out mig_rc
    local -a web_args=()
    if [ "$WEB" = lan ]; then
        web_args+=(--web-lan)
    fi
    set +e
    mig_out="$(cd "$target" && PYTHONPATH="$target" python3 -m gnos_ng.updater.migrate apply \
        --config "$ini_path" --from "$old_ver" --to "$new_ver" --setup "${web_args[@]}" 2>&1)"
    mig_rc=$?
    set -e
    if [ "$mig_rc" -eq 0 ]; then
        local n
        n="$(printf '%s\n' "$mig_out" | python3 -c 'import json, sys
for line in sys.stdin:
    line = line.strip()
    if line.startswith("{") and line.endswith("}"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d.get("added"), list):
            print(len(d["added"]))
            break
')"
        echo "  Settings: ${n:-0} new keys added"
    else
        warn "Settings migration failed (backup: $archive). Migration output:"
        printf '%s\n' "$mig_out" | sed 's/^/    /' >&2
        return 1
    fi
}

check_upgrade_deps() {
    local target="$1" ini_path="$2"
    say "Checking dependencies"
    if PYTHONPATH="$target" python3 -c "import gnos_ng.ui_textual" >/dev/null 2>&1; then
        echo "  Textual UI: OK"
    else
        warn "Textual UI is not installed (curses fallback is used)."
        if [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ "$CHECK_ONLY" != yes ] && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
            if confirm "Install python3-textual / textual now?"; then
                pip3 install --user textual || true
            fi
        fi
    fi
    if [ -f "$ini_path" ] && grep -qi "direwolf" "$ini_path"; then
        if command -v direwolf >/dev/null 2>&1; then
            echo "  Direwolf: OK"
        else
            warn "Direwolf is not installed (needed for AX.25/VHF)."
        fi
    fi
    if [ -f "$ini_path" ] && ! grep -qiE '^transport\s*=\s*none' "$ini_path"; then
        if command -v mercury >/dev/null 2>&1; then
            echo "  Mercury: OK"
        else
            warn "Mercury is not installed (needed for HF)."
        fi
    fi
}

install_web_cert() {
    local cfg_dir="$1"
    [ -n "$cfg_dir" ] || return 1
    if ! (cd "$HERE" && python3 -m gnos_ng.web.selfcert "$cfg_dir" >>"$SETUP_LOG" 2>&1) \
        || [ ! -f "$cfg_dir/web-ca.pem" ]; then
        return 1
    fi
    local ok=1 update_ca=""
    if command -v update-ca-certificates >/dev/null 2>&1; then
        update_ca="update-ca-certificates"
    elif [ -x /usr/sbin/update-ca-certificates ]; then
        update_ca="/usr/sbin/update-ca-certificates"
    fi
    if [ -d /usr/local/share/ca-certificates ] && [ -n "$update_ca" ]; then
        $SUDO cp "$cfg_dir/web-ca.pem" /usr/local/share/ca-certificates/gnos-ng.crt >>"$SETUP_LOG" 2>&1 \
            && $SUDO chmod 644 /usr/local/share/ca-certificates/gnos-ng.crt >>"$SETUP_LOG" 2>&1 \
            && $SUDO "$update_ca" >>"$SETUP_LOG" 2>&1 \
            && ok=0 || true
    fi
    if ! command -v certutil >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        $SUDO apt-get install -y -qq libnss3-tools >>"$SETUP_LOG" 2>&1 || true
    fi
    if command -v certutil >/dev/null 2>&1; then
        mkdir -p "$HOME/.pki/nssdb"
        if [ ! -f "$HOME/.pki/nssdb/cert9.db" ]; then
            certutil -d "sql:$HOME/.pki/nssdb" -N --empty-password >>"$SETUP_LOG" 2>&1 || true
        fi
        certutil -d "sql:$HOME/.pki/nssdb" -D -n "gnos-ng Local CA" >>"$SETUP_LOG" 2>&1 || true
        if certutil -d "sql:$HOME/.pki/nssdb" -A -t "C,," -n "gnos-ng Local CA" -i "$cfg_dir/web-ca.pem" >>"$SETUP_LOG" 2>&1; then
            ok=0
        fi
        for ff_base in "$HOME/.mozilla/firefox" "$HOME/snap/firefox/common/.mozilla/firefox" "$HOME/.var/app/org.mozilla.firefox/.mozilla/firefox"; do
            [ -d "$ff_base" ] || continue
            for ff_prof in "$ff_base"/*; do
                [ -f "$ff_prof/cert9.db" ] || continue
                certutil -d "sql:$ff_prof" -D -n "gnos-ng Local CA" >>"$SETUP_LOG" 2>&1 || true
                certutil -d "sql:$ff_prof" -A -t "C,," -n "gnos-ng Local CA" -i "$cfg_dir/web-ca.pem" >>"$SETUP_LOG" 2>&1 || true
            done
        done
    fi
    if [ -f /usr/local/share/ca-certificates/gnos-ng.crt ] && [ ! -f /etc/firefox/policies/policies.json ]; then
        $SUDO mkdir -p /etc/firefox/policies >>"$SETUP_LOG" 2>&1 || true
        printf '{\n  "policies": {\n    "Certificates": {\n      "ImportEnterpriseRoots": true,\n      "Install": ["/usr/local/share/ca-certificates/gnos-ng.crt"]\n    }\n  }\n}\n' \
            | $SUDO tee /etc/firefox/policies/policies.json >/dev/null 2>&1 || true
    fi
    return "$ok"
}

confirm() {
    [ "$ASSUME_YES" = yes ] && return 0
    local answer
    read -r -p "$1 [Y/n] " answer
    [ -z "$answer" ] || [ "${answer,,}" = y ] || [ "${answer,,}" = yes ] || [ "${answer,,}" = j ]
}

allow_web_firewall_port() {
    local port="$1"
    [[ "$port" =~ ^[0-9]{1,5}$ ]] || return 0
    (cd "$HERE" && PYTHONPATH="$HERE" python3 -c \
        'import sys; from gnos_ng.web.firewall import allow_ufw; allow_ufw(int(sys.argv[1]))' "$port") \
        >>"$SETUP_LOG" 2>&1 || warn "ufw: could not allow LAN access to TCP $port"
}

perform_upgrade() (
    local target="$1"
    local old_ver new_ver ini_path archive restart_svc="no"
    local stage="" previous="" external_old="" external_new="" switched="no" installed="no"
    local external_applied="no" real_ini=""
    umask 077
    trap '
        rc=$?
        if [ "$rc" -ne 0 ]; then
            if [ "$installed" = yes ]; then mv -- "$target" "$stage" || exit 1; fi
            if [ "$switched" = yes ]; then mv -- "$previous" "$target" || exit 1; fi
            if [ "$external_applied" = yes ]; then
                mv -f -- "$external_old" "$real_ini" || exit 1
            fi
            if [ "$restart_svc" = yes ]; then $SUDO systemctl start gnos-ng.service || true; fi
        fi
        if [ -n "$stage" ]; then rm -rf -- "$stage"; fi
        if [ -n "$external_new" ]; then rm -f -- "$external_new"; fi
        if [ -n "$external_old" ]; then rm -f -- "$external_old"; fi
    ' EXIT
    old_ver="$(read_gnos_version "$target" || echo "0.0.0")"
    new_ver="$(read_gnos_version "$HERE" || echo "0.0.0")"
    ini_path="$(find_upgrade_ini "$target")" || exit 1

    if ! version_le "$old_ver" "$new_ver"; then
        echo "Existing installation in $target is newer ($old_ver > $new_ver); skipping upgrade."
        return 1
    fi

    if [ "$ASSUME_YES" != yes ]; then
        local ans
        read -r -p "Found gnos-ng $old_ver in $target. Upgrade to $new_ver? [Y/n] " ans
        case "${ans,,}" in
            ""|y|yes|j|ja) ;;
            *) return 1 ;;
        esac
    else
        echo "Found gnos-ng $old_ver in $target. Upgrading to $new_ver."
    fi

    say "Upgrading gnos-ng $old_ver -> $new_ver in $target"

    if [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ "$CHECK_ONLY" != yes ]; then
        if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet gnos-ng.service 2>/dev/null; then
            if [ "$ASSUME_YES" = yes ] || { [ -t 0 ] && confirm "gnos-ng.service is active. Stop it now and restart after upgrade?"; }; then
                $SUDO systemctl stop gnos-ng.service || die "GNOS service could not be stopped."
                restart_svc="yes"
            else
                die "GNOS service is still running. Upgrade cancelled."
            fi
        elif command -v pgrep >/dev/null 2>&1 && pgrep -f "python3 -m gnos_ng.*--background" >/dev/null 2>&1; then
            if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
                die "gnos-ng is running in the background. Stop gnos in the web interface (Quit gnos) and re-run the upgrade."
            fi
            warn "gnos-ng is running in the background."
            local _wait_enter
            read -r -p "Stop gnos in the web interface (Quit gnos) (not during a transmission), then press Enter..." _wait_enter
        elif command -v pgrep >/dev/null 2>&1 && pgrep -f "python3 -m gnos_ng" >/dev/null 2>&1; then
            if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
                die "gnos-ng is running (e.g. in tmux). Stop it manually (not during a transmission) and re-run the upgrade."
            fi
            warn "gnos-ng process is running (e.g. in tmux)."
            local _wait_enter
            read -r -p "Stop gnos (not during a transmission), then press Enter..." _wait_enter
        fi
        if command -v pgrep >/dev/null 2>&1 && pgrep -f "[p]ython[0-9.]* .*[-]m gnos_ng" >/dev/null 2>&1; then
            die "A GNOS process is still running. Upgrade cancelled."
        fi
    fi

    local had_web_enabled="no"
    if [ -f "$ini_path" ] && python3 - "$ini_path" <<'PY'
import configparser, sys
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read(sys.argv[1], encoding="utf-8-sig")
sys.exit(0 if cp.has_option("web", "enabled") else 1)
PY
    then
        had_web_enabled="yes"
    fi

    archive="$(backup_existing_install "$target" "$old_ver")" || die "Upgrade backup failed."
    echo "  Backup: $archive"

    stage="$(mktemp -d "$(dirname "$target")/.gnos-upgrade.XXXXXX")" || die "Cannot create staging directory."
    previous="${stage}.previous"
    cp -a -- "$target/." "$stage/" || die "Cannot stage the existing installation."
    copy_upgrade_files "$HERE" "$stage" || die "Cannot stage the new program files."
    (cd "$stage" && PYTHONPATH="$stage" python3 -m gnos_ng --version >/dev/null) ||
        die "Staged program validation failed."
    real_ini="$ini_path"
    if [ -f "$ini_path" ]; then
        case "$ini_path" in
            "$target/"*) ini_path="$stage/${ini_path#"$target/"}" ;;
            *)
                external_old="$(mktemp "${ini_path}.gnos-before.XXXXXX")" || die "Cannot stage external INI."
                external_new="$(mktemp "${ini_path}.gnos-next.XXXXXX")" || die "Cannot stage external INI."
                cp -p -- "$ini_path" "$external_old" && cp -p -- "$ini_path" "$external_new" ||
                    die "Cannot save external INI."
                ini_path="$external_new"
                ;;
        esac
    fi

    if [ -f "$ini_path" ]; then
        local ini_out
        ini_out="$(upgrade_ini_config "$stage" "$ini_path")" || die "Cannot stage configuration."
        echo "  Configuration updated: $real_ini"
        if echo "$ini_out" | grep -q "HAMNET_NO_KEY"; then
            echo "  HAMNET: no key set (optional - only needed if the server requires one)"
        fi
        run_upgrade_questions "$old_ver" "$ini_path" "$had_web_enabled" || die "Cannot stage setup settings."
        if [ "$had_web_enabled" = "yes" ] && python3 - "$ini_path" <<'PY'
import configparser, sys
path = sys.argv[1]
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read(path, encoding="utf-8-sig")
val = cp.get("web", "enabled", fallback="").strip().lower()
if val not in ("no", "false", "0", "off"):
    sys.exit(1)
with open(path, "rb") as f:
    raw = f.read().decode("utf-8-sig")
nl = "\r\n" if "\r\n" in raw else "\n"
lines = raw.splitlines()
in_web = False
web_start = None
web_end = None
found_host = False
for i, line in enumerate(lines):
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        if in_web:
            web_end = i
            break
        if s[1:-1].strip().lower() == "web":
            in_web = True
            web_start = i
            web_end = len(lines)
    elif in_web and not s.startswith(";") and not s.startswith("#") and "=" in s:
        k = s.split("=", 1)[0].strip().lower()
        if k == "enabled":
            lines[i] = "enabled = yes"
        elif k == "host":
            lines[i] = "host = 127.0.0.1"
            found_host = True
if web_start is not None and not found_host:
    at = web_end if web_end is not None else len(lines)
    while at > web_start + 1 and not lines[at - 1].strip():
        at -= 1
    lines[at:at] = ["host = 127.0.0.1"]
with open(path, "w", encoding="utf-8") as f:
    f.write(nl.join(lines) + nl)
sys.exit(0)
PY
        then
            echo "  Web interface enabled (this computer only, 127.0.0.1) - required without a terminal window."
        fi
        run_setup_migration "$stage" "$ini_path" "$old_ver" "$new_ver" "$archive" ||
            die "Cannot migrate settings."
    else
        warn "No existing gnos.ini found at $ini_path."
    fi

    mv -- "$target" "$previous" || die "Cannot save the previous installation."
    switched="yes"
    if [ -n "$external_old" ]; then
        mkdir -m 700 -- "$previous/.gnos-config-backup" &&
            cp -- "$external_old" "$previous/.gnos-config-backup/gnos.ini" &&
            chmod 600 "$previous/.gnos-config-backup/gnos.ini" &&
            printf '%s\n' "$real_ini" > "$previous/.gnos-config-backup/original-path" ||
            die "Cannot retain the previous external configuration."
    fi
    mv -- "$stage" "$target" || die "Cannot activate the staged installation."
    installed="yes"
    if [ -n "$external_new" ]; then
        mv -f -- "$external_new" "$real_ini" || die "Cannot activate the migrated configuration."
        external_applied="yes"
    fi
    ini_path="$real_ini"
    echo "  Program files updated in $target"
    echo "  Previous installation: $previous"
    check_upgrade_deps "$target" "$ini_path"
    if [ -f "$ini_path" ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
        local upg_web
        upg_web="$(python3 -c 'import configparser,sys; cp=configparser.ConfigParser(interpolation=None,strict=False); cp.read(sys.argv[1],encoding="utf-8-sig"); print(cp.get("web","enabled",fallback="").strip().lower())' "$ini_path" 2>/dev/null || true)"
        if [ "$upg_web" = "yes" ] || [ "$upg_web" = "true" ] || [ "$upg_web" = "1" ]; then
            if install_web_cert "$(dirname "$ini_path")"; then
                echo "  HTTPS certificate trusted for Chrome/Chromium/Firefox."
            fi
            local upg_port
            upg_port="$(cd "$target" && PYTHONPATH="$target" python3 - "$ini_path" <<'PY'
import sys
from gnos_ng.config import Config
from gnos_ng.web.server import is_loopback

cfg = Config(sys.argv[1])
if cfg.getbool("web", "https", True) and not is_loopback(cfg.get("web", "host")):
    print(cfg.getint("web", "port", 8780))
PY
)" || upg_port=""
            allow_web_firewall_port "$upg_port"
        fi
    fi

    if [ "$restart_svc" = "yes" ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
        $SUDO systemctl start gnos-ng.service || die "The upgraded GNOS service did not start."
        echo "  gnos-ng.service restarted."
    fi

    chmod +x "$target/gnos-service.sh" 2>/dev/null || true
    (cd "$target" && PYTHONPATH="$target" python3 -m gnos_ng.service patch-start-sh "$target" >/dev/null 2>&1) || true
    if [ "$SERVICE_MODE" = yes ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ "$CHECK_ONLY" != yes ] && [ -x "$target/gnos-service.sh" ]; then
        "$target/gnos-service.sh" enable --config "$ini_path" --yes
        restart_svc="yes"
    fi

    # UKW/UHF: Geraet auf FM-D mit dem breitesten Filter stellen; rig/civ und
    # modem kommen aus der bestehenden gnos.ini.  Fehler sind nie fatal.
    apply_upgrade_packet_fm "$ini_path"

    # Kurzwelle: Geraet auf USB-D mit mind. 3 kHz Filter stellen; CAT-Daten
    # aus gnos.ini bzw. Mercury-INI.  Fehler sind nie fatal.
    apply_upgrade_hf_usb_data "$ini_path"

    (cd "$target" && PYTHONPATH="$target" python3 -m gnos_ng.background refresh-desktop "$target" >/dev/null 2>&1) || true

    say "Upgrade complete ($old_ver -> $new_ver)"
    if [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ "${ASSUME_YES:-no}" != yes ] \
        && [ "$SERVICE_MODE" != yes ] \
        && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] \
        && [ -z "${SSH_CONNECTION:-}${SSH_CLIENT:-}${SSH_TTY:-}" ] \
        && [ -z "${GNOS_NO_AUTOSTART:-}" ] \
        && [ "$restart_svc" != "yes" ] \
        && ! (command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet gnos-ng.service 2>/dev/null) \
        && [ -x "$target/gnos-desktop.sh" ]; then
        nohup "$target/gnos-desktop.sh" >/dev/null 2>&1 &
    fi
    return 0
)

if [ "$UPGRADE_MODE" != no ]; then
    UPGRADE_FOUND=""
    if [ -n "$UPGRADE_TARGET" ]; then
        [ -d "$UPGRADE_TARGET" ] || die "Upgrade target directory not found: $UPGRADE_TARGET"
        if [ "$(cd "$UPGRADE_TARGET" && pwd -P)" = "$(cd "$HERE" && pwd -P)" ]; then
            die "$UPGRADE_TARGET is this new package itself, not the installation. Give the folder of the installed gnos-ng."
        fi
        # auch ein ausdruecklicher Ordner wird geprueft (alter/fehlgeschlagener
        # Versionsordner, Startpfad-Symlink wird aufgeloest)
        loc_rc=0
        UPGRADE_FOUND="$(LOCATE_EXPLICIT=1 locate_install "$UPGRADE_TARGET")" || loc_rc=$?
        [ "$loc_rc" -eq 3 ] && exit 1
        [ "$loc_rc" -eq 0 ] || \
            die "No usable gnos-ng installation in $UPGRADE_TARGET (see the messages above)."
    else
        loc_rc=0
        UPGRADE_FOUND="$(detect_existing_install)" || loc_rc=$?
        [ "$loc_rc" -eq 3 ] && exit 1
        [ "$loc_rc" -eq 0 ] || UPGRADE_FOUND=""
    fi
    if [ -n "$UPGRADE_FOUND" ]; then
        if perform_upgrade "$UPGRADE_FOUND"; then
            exit 0
        fi
        # ausdruecklich --upgrade: nie in eine Neueinrichtung weiterlaufen
        if [ "$UPGRADE_MODE" = yes ]; then
            die "Upgrade not done; nothing was changed. For a new installation use --fresh."
        fi
    elif [ "$UPGRADE_MODE" = yes ]; then
        die "No existing gnos-ng installation found to upgrade. If it is installed, give its folder: $0 --upgrade <folder>"
    fi
fi

# Bei einer Neuinstallation (ohne --upgrade bzw. Upgrade nicht ausgefuehrt)
# alle vorhandenen GNOS-Benutzerdaten als .bak sichern und aus den aktiven
# Pfaden entfernen, damit eine echte Neuinstallation ("from scratch") startet.
GNOS_OLD_DIRS=()
for d in "$HOME/.config/gnos-ng" "$HOME/.local/share/gnos-ng" "$HOME/.local/state/gnos-ng" "$HOME/.cache/gnos-ng"; do
    [ -e "$d" ] && GNOS_OLD_DIRS+=("$d")
done
if [ "$CHECK_ONLY" != yes ] && [ "${#GNOS_OLD_DIRS[@]}" -gt 0 ]; then
    warn "Existing gnos-ng installation data found:"
    for d in "${GNOS_OLD_DIRS[@]}"; do
        echo "  - $d"
    done
    echo "  Without --upgrade, this setup performs a complete fresh installation from scratch."
    echo "  All existing settings and data (config, MHeard, mailbox, broadcasts, logs) will be"
    echo "  backed up as .bak folders and cleared from the active paths so everything is set up new."
    echo "  To keep your existing installation and data, abort and run: $0 --upgrade <folder>"
    if [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
        read -r -p "Continue with fresh installation from scratch (back up old data to .bak and delete active data)? [y/N] " answer
        case "${answer,,}" in
            y|yes|j|ja) ;;
            *) die "Aborted; existing gnos-ng configuration and data were kept. Use $0 --upgrade <folder> to update." ;;
        esac
    fi
    if [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
        if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet gnos-ng.service 2>/dev/null; then
            if [ "$ASSUME_YES" = yes ] || { [ -t 0 ] && confirm "gnos-ng.service is active. Stop it now before clearing old data?"; }; then
                $SUDO systemctl stop gnos-ng.service || die "gnos-ng.service could not be stopped."
            else
                die "Aborted; stop gnos-ng.service before running a fresh installation."
            fi
        fi
        if command -v pgrep >/dev/null 2>&1 && pgrep -f 'python3 -m gnos_ng --config' >/dev/null 2>&1; then
            if [ "$ASSUME_YES" = yes ] || { [ -t 0 ] && confirm "gnos is running and could write old data back. Close gnos now?"; }; then
                kill $(pgrep -f 'python3 -m gnos_ng --config' 2>/dev/null) 2>/dev/null || true
                for _ in $(seq 1 20); do
                    pgrep -f 'python3 -m gnos_ng --config' >/dev/null 2>&1 || break
                    sleep 0.5
                done
            else
                die "Aborted; close gnos before running a fresh installation."
            fi
        fi
    fi
    rm -f "$HERE/start.sh"
    for d in "${GNOS_OLD_DIRS[@]}"; do
        bak="${d}.bak"
        if [ -e "$bak" ]; then
            bak="${d}.bak-$(date +%Y%m%d-%H%M%S)"
        fi
        mv "$d" "$bak"
        echo "  Previous data moved to backup: $bak"
    done
fi

# ---------------------------------------------------------------- requirements
# CM108-GPIO-Interface (Digirig Lite u. a.): PTT ueber /dev/hidrawN statt
# CAT/seriell.  "python3 -m gnos_ng.hwdetect cm108" liefert je Geraet eine
# Zeile: name<TAB>hid<TAB>gpio<TAB>card<TAB>vid:pid<TAB>writable(yes|no).
# Das Kommando kann in aelteren Staenden fehlen -> nie ein Fehler; im
# Testmodus ueberschreibbar ueber GNOS_CM108_FAKE.
cm108_scan() {
    if [ -n "${GNOS_CM108_FAKE:-}" ] && [ "${GNOS_SETUP_TEST:-0}" = 1 ]; then
        printf '%s\n' "$GNOS_CM108_FAKE"
        return 0
    fi
    (cd "$HERE" && python3 -m gnos_ng.hwdetect cm108 2>>"$SETUP_LOG") || true
}

# erste Zeile aus cm108_scan in die Felder zerlegen (ein Interface ist der
# Normalfall); keine Zeile = nichts gefunden.
cm108_detect() {
    local first
    CM108_ROWS="$(cm108_scan)"
    first="$(head -n 1 <<<"$CM108_ROWS")"
    # per cut (nicht read): leere Felder (z. B. Karte) duerfen die Spalten nicht verschieben
    CM108_NAME="$(cut -f1 <<<"$first")"
    CM108_HID="$(cut -f2 <<<"$first")"
    CM108_GPIO="$(cut -f3 <<<"$first")"; CM108_GPIO="${CM108_GPIO:-3}"
    CM108_CARD="$(cut -f4 <<<"$first")"
    CM108_ID="$(cut -f5 <<<"$first")"
    CM108_WRITABLE=no
    [ "$(cut -f6 <<<"$first")" = yes ] && CM108_WRITABLE=yes
    CM108_USB="$(cut -f7 <<<"$first")"
    # Vorgabe/Automatik nur fuer die Digirig-Kennung 0d8c:0012; andere CM108-
    # Adapter (z. B. reine USB-Soundkarten) werden nur angeboten, nie von selbst gewaehlt
    CM108_IS_DIGIRIG=no
    [ "$CM108_ID" = "0d8c:0012" ] && CM108_IS_DIGIRIG=yes
    dbg "cm108: $(tr '\t\n' ' ;' <<<"$CM108_ROWS")"
}

# a radio on USB (CAT port with a radio name, a radio sound card, or a
# CM108/Digirig interface)?
radio_plugged() {
    ls /dev/serial/by-id/ 2>/dev/null | grep -q -E 'IC-[0-9]|FT-[0-9]|TS-[0-9]|CP210|Digirig' && return 0
    grep -q -E 'USB Audio CODEC|C-Media' /proc/asound/cards 2>/dev/null && return 0
    [ -n "$CM108_HID" ]
}

# Digirig Lite/CM108 schon vor der Installationsart-Frage erkennen.
cm108_detect

# Installation type: with radio ("full") or MeshCom only (no radio, Mercury,
# rigctld or PTT test).  The screen is always the full one ([ui] profile).
if [ "$MESH_ONLY" = ask ]; then
    if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
        MESH_ONLY=yes
    else
        echo "Installation type (the screen is the same, with all windows):"
        echo "  1) MeshCom only (no radio, no Mercury)"
        echo "  2) Full: radio (VHF/UHF and/or HF) and MeshCom"
        echo "  3) Hamnet only: no radio interface - connect to the central station"
        echo "     over HAMNET (TCP/IP) as if by radio (mail, mailbox, convers, broadcasts)"
        if radio_plugged; then
            echo "  A radio (or radio interface) is connected to this computer."
            read -r -p "Choice [1/2/3, default 2]: " answer
            case "${answer,,}" in 1|m|mesh) MESH_ONLY=yes ;; 3|h|hamnet) MESH_ONLY=yes; HAMNET_ONLY=yes; HAMNET=yes ;; *) MESH_ONLY=no ;; esac
        else
            read -r -p "Choice [1/2/3, default 1]: " answer
            case "${answer,,}" in 2|f|full) MESH_ONLY=no ;; 3|h|hamnet) MESH_ONLY=yes; HAMNET_ONLY=yes; HAMNET=yes ;; *) MESH_ONLY=yes ;; esac
        fi
    fi
fi
UI_PROFILE=advanced
[ "$MONITOR" = ask ] && MONITOR=yes
if [ "$HAMNET_ONLY" = yes ]; then
    echo "Mode:         Hamnet only (no radio/Mercury, central station over HAMNET)"
elif [ "$MESH_ONLY" = yes ]; then
    echo "Mode:         MeshCom only (no radio/Mercury)"
fi

say "Checking requirements"
command -v sudo >/dev/null 2>&1 || die "sudo is missing. Please install it first."
# Im Testmodus (GNOS_SETUP_TEST=1) darf nichts systemweit passieren: die
# sudo-Vorabpruefung entfaellt, weil eine MeshCom-/Hamnet-only-Erstinstallation
# ohne sudo auskommt (kein apt, keine Gruppen, keine Firewall-Regeln).
if [ "$CHECK_ONLY" != yes ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
    if ! $SUDO -n true >/dev/null 2>&1; then
        if [ -t 0 ]; then
            $SUDO true >/dev/null 2>&1 || die "sudo does not work."
        else
            die "sudo needs a password; please run the setup in a terminal."
        fi
    fi
fi

MISSING_NAMES=()
MISSING_PKGS=()
need_cmd() {
    local cmd="$1" pkg="$2"
    if ! command -v "$cmd" >/dev/null 2>&1; then
        MISSING_NAMES+=("$cmd (package: $pkg)")
        MISSING_PKGS+=("$pkg")
    fi
}
REQUIRED_CMDS=(
    "python3:python3" "wget:wget" "gpg:gnupg"
    "arecord:alsa-utils" "rigctl:libhamlib-utils"
    "ss:iproute2" "pgrep:procps" "systemctl:systemd"
    "apt-get:apt" "dpkg:dpkg" "bash:bash"
    "sed:sed" "grep:grep" "awk:gawk" "tar:tar" "gzip:gzip"
    "tee:coreutils" "tr:coreutils" "tail:coreutils"
    "seq:coreutils" "mktemp:coreutils"
)
if [ "$MESH_ONLY" = yes ]; then
    # no radio/Mercury: no ALSA, no Hamlib, no apt key
    FILTERED=()
    for spec in "${REQUIRED_CMDS[@]}"; do
        case "${spec%%:*}" in arecord|rigctl|gpg) ;; *) FILTERED+=("$spec") ;; esac
    done
    REQUIRED_CMDS=("${FILTERED[@]}")
fi
if [ "$SERVICE_MODE" = yes ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ]; then
    REQUIRED_CMDS+=("tmux:tmux")
fi
for spec in "${REQUIRED_CMDS[@]}"; do
    need_cmd "${spec%%:*}" "${spec##*:}"
done
if [ ! -f /etc/ssl/certs/ca-certificates.crt ]; then
    MISSING_NAMES+=("TLS certificates (package: ca-certificates)")
    MISSING_PKGS+=("ca-certificates")
fi

if [ ${#MISSING_NAMES[@]} -gt 0 ]; then
    echo "Missing requirements:"
    printf '  - %s\n' "${MISSING_NAMES[@]}"
    if [ "$CHECK_ONLY" = yes ]; then
        die "Please install the missing packages."
    fi
    if confirm "Install these packages now via apt?"; then
        # remove duplicate package names
        PKGS=()
        for pkg in "${MISSING_PKGS[@]}"; do
            case " ${PKGS[*]} " in
                *" $pkg "*) ;;
                *) PKGS+=("$pkg") ;;
            esac
        done
        $SUDO apt-get update -qq
        apt_quiet install -y "${PKGS[@]}"
    else
        die "The setup cannot continue without these requirements."
    fi
fi

# check again after installing
for spec in "${REQUIRED_CMDS[@]}"; do
    command -v "${spec%%:*}" >/dev/null 2>&1 \
        || die "Requirement still missing: ${spec%%:*}"
done
[ -f /etc/ssl/certs/ca-certificates.crt ] \
    || die "TLS certificates still missing (/etc/ssl/certs/ca-certificates.crt)."

# check the Hamlib model
if [ "$MESH_ONLY" != yes ]; then
case "$RIG_MODEL" in
    ''|*[!0-9]*) die "--rig-model expects a number (see rigctl -l)." ;;
esac
if ! LC_ALL=C rigctl -l 2>/dev/null | awk '{print $1}' | grep -qx "$RIG_MODEL"; then
    die "Hamlib model $RIG_MODEL unknown. List: rigctl -l | less"
fi
fi

# Python version and required modules
PYV="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "Python 3.9 or newer required, found $PYV."
python3 -c 'import sqlite3, curses' 2>/dev/null \
    || die "Python modules sqlite3/curses missing. Please install python3 completely."
echo "  Python $PYV with sqlite3/curses OK"
[ "$MESH_ONLY" = yes ] || dbg "default Hamlib model $RIG_MODEL, CAT $SERIAL_BAUD baud"

# Textual is optional; without it the curses UI is used.  Usable means: the
# gnos screen can be loaded (Debian 12 ships Textual 0.1.x, which is too old
# and has no textual.__version__ - the setup aborted there).
textual_usable() {
    (cd "$HERE" && python3 -c 'import gnos_ng.ui_textual') >/dev/null 2>&1
}
# the package of this distribution is known and older than gnos needs
textual_candidate_old() {
    local c
    c="$(LC_ALL=C apt-cache policy python3-textual 2>/dev/null | awk '/Candidate:/ {print $2}')"
    [ -n "$c" ] && [ "$c" != "(none)" ] && ! dpkg --compare-versions "$c" ge 0.60
}
textual_version() {
    python3 -c 'from importlib.metadata import version; print(version("textual"))' \
        2>/dev/null || echo "unknown"
}
if textual_usable; then
    echo "  Textual $(textual_version) OK (modern UI available)"
elif python3 -c 'import textual' >/dev/null 2>&1; then
    echo "  Textual $(textual_version) is too old for gnos; the curses screen is used."
elif [ "$CHECK_ONLY" = yes ] || [ "${GNOS_SETUP_TEST:-0}" = 1 ]; then
    echo "  Textual missing (curses fallback)"
elif [ "$TEXTUAL" != no ] && textual_candidate_old; then
    echo "  The modern screen of this system is too old; the curses screen is used."
elif [ "$TEXTUAL" != no ]; then
    if [ "$TEXTUAL" = yes ] || confirm "Install the modern Textual screen (python3-textual)?"; then
        $SUDO apt-get update -qq
        TC="$(LC_ALL=C apt-cache policy python3-textual 2>/dev/null | awk '/Candidate:/ {print $2}')"
        if [ -z "$TC" ] || [ "$TC" = "(none)" ] || ! dpkg --compare-versions "$TC" ge 0.60; then
            echo "  python3-textual of this system (${TC:-none}) is too old; the curses screen is used."
        elif apt_quiet install -y python3-textual; then
            if textual_usable; then
                echo "  Textual $(textual_version) installed"
            else
                warn "Textual was installed but cannot be used. curses stays active."
            fi
        else
            warn "python3-textual could not be installed. curses stays active."
        fi
    else
        echo "  Textual skipped (curses fallback)"
    fi
fi

# distribution: the package repository is for Debian 13 (Trixie)
if [ -r /etc/os-release ]; then
    . /etc/os-release
fi
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" != vhf ] && [ "${VERSION_CODENAME:-}" != "trixie" ]; then
    warn "This setup is meant for Debian 13 (Trixie)."
    warn "Found: ${PRETTY_NAME:-unknown distribution}."
    warn "Shortwave (Mercury) needs Debian 13; VHF/UHF and the MeshCom client"
    warn "also work on Debian 12."
    if [ "$CHECK_ONLY" != yes ]; then
        confirm "Continue anyway?" || die "Aborted."
    fi
fi

# write permissions
[ -w "$HERE" ] || die "Directory not writable: $HERE"
[ -w "$HOME" ] || die "Home directory not writable: $HOME"

# free space (at least 100 MB)
AVAIL_KB="$(df -Pk "$HOME" 2>/dev/null | awk 'NR==2 {print $4}')"
if [ -n "${AVAIL_KB:-}" ] && [ "$AVAIL_KB" -lt 102400 ]; then
    warn "Only ${AVAIL_KB} kB free in $HOME; at least 100 MB recommended."
fi

# groups for serial port and audio (radio only): beginners cannot do that
# by hand, so the setup adds them and continues with the new rights.
if [ "$MESH_ONLY" != yes ]; then
    ME="$(id -un)"          # $USER is not set everywhere (e.g. containers)
    MISSING_GROUPS=()
    for grp in dialout audio; do
        if getent group "$grp" >/dev/null 2>&1 \
                && ! id -nG | tr ' ' '\n' | grep -qx "$grp"; then
            MISSING_GROUPS+=("$grp")
        fi
    done
    if [ ${#MISSING_GROUPS[@]} -gt 0 ]; then
        echo "Your user may not yet use the radio's USB ports (group ${MISSING_GROUPS[*]})."
        if [ "$CHECK_ONLY" = yes ] || [ -n "${GNOS_SETUP_REGROUPED:-}" ]; then
            warn "Please run: sudo usermod -aG $(IFS=,; echo "${MISSING_GROUPS[*]}") $ME, then log in again."
        elif confirm "Add this permission now?"; then
            $SUDO usermod -aG "$(IFS=,; echo "${MISSING_GROUPS[*]}")" "$ME"
            GROUPS_ADDED="${MISSING_GROUPS[*]}"
            echo "  Done. The setup continues with the new permission."
            # a new sudo session of the same user reads the groups again
            # sudo leert die Umgebung: Desktop-Sitzung mitgeben, sonst
            # entfielen Tonausgabe-Pruefung und Desktop-Symbol still
            exec $SUDO -u "$ME" env GNOS_SETUP_REGROUPED="$GROUPS_ADDED" \
                XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-}" DISPLAY="${DISPLAY:-}" \
                WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-}" XAUTHORITY="${XAUTHORITY:-}" \
                DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-}" \
                XDG_CURRENT_DESKTOP="${XDG_CURRENT_DESKTOP:-}" \
                bash "$HERE/setup.sh" ${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"} \
                --mesh-or-full "$([ "$MESH_ONLY" = yes ] && echo mesh || echo full)"
        fi
    fi
fi

# network to the Mercury repository
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" != vhf ] && ! wget -q --spider --timeout=15 https://debian.hermes.radio/hermes/hermes.key; then
    die "No connection to debian.hermes.radio. Check internet/proxy."
fi

if [ "$CHECK_ONLY" = yes ]; then
    say "All requirements met"
    exit 0
fi

# ---------------------------------------------------------------- callsign
# Amateur radio callsign: base must contain at least one letter and one digit
# (rejects accidental y/n/j answers; max 6 chars for radio, max 7 for MeshCom).
valid_callsign() {
    local c="${1^^}" max="${2:-6}" base ssid
    [[ "$c" =~ ^[A-Z0-9]{2,7}(-[0-9]{1,2})?$ ]] || return 1
    base="${c%%-*}"
    [ "${#base}" -le "$max" ] || return 1
    [[ "$base" =~ [A-Z] ]] && [[ "$base" =~ [0-9] ]] || return 1
    if [ "$max" -le 6 ] && [[ "$c" == *-* ]]; then
        ssid="${c##*-}"
        [ "$((10#$ssid))" -le 15 ] || return 1
    fi
    return 0
}

# The station callsign must not use SSID 7: it is reserved for mail.
station_callsign() {
    valid_callsign "$1" 6 || return 1
    [[ "$1" == *-* ]] || return 1
    [[ "$1" == *-* ]] && [ "$((10#${1##*-}))" -eq 7 ] && return 1
    return 0
}

ask_callsign() {
    local prompt="$1" default="$2" max="${3:-6}" allow_empty="${4:-no}" ans
    while :; do
        if [ -n "$default" ]; then
            read -r -p "$prompt [$default]: " ans
            ans="${ans:-$default}"
        else
            read -r -p "$prompt: " ans
        fi
        ans="$(echo "$ans" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
        if [ -z "$ans" ] && [ "$allow_empty" = yes ]; then
            echo ""; return 0
        fi
        if valid_callsign "$ans" "$max"; then
            echo "$ans"; return 0
        fi
        warn "Invalid callsign '$ans' (must contain letters and a digit, e.g. DL1ABC-1)." >&2
    done
}

if [ -z "$CALL" ] && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
    CALL="$(ask_callsign "Your callsign with SSID (e.g. DL1ABC-1)" "" 6 no)"
elif [ -n "$CALL" ] && ! valid_callsign "$CALL" 6 && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
    warn "Invalid callsign '$CALL'."
    CALL="$(ask_callsign "Your callsign with SSID (e.g. DL1ABC-1)" "" 6 no)"
fi
[ -n "$CALL" ] || die "No callsign given."
CALL="$(echo "$CALL" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
valid_callsign "$CALL" 6 || die "Invalid callsign '$CALL' (must contain letters and a digit, e.g. DL1ABC-1)."
while ! station_callsign "$CALL" && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; do
    warn "Enter an SSID (0-15); SSID 7 is reserved for mail."
    CALL="$(ask_callsign "Your callsign with SSID (e.g. DL1ABC-1)" "" 6 no)"
done
station_callsign "$CALL" || die "A station callsign must include an SSID (0-15); SSID 7 is reserved for mail."
BASE_CALL="${CALL%%-*}"
if [[ "$CALL" == *-* ]]; then SSID="${CALL##*-}"; else SSID=0; fi
HOSTNAME_DEFAULT="$(echo "$BASE_CALL" | tr '[:upper:]' '[:lower:]')"

MCONF=""
TRANSPORT="vara-arq"
BEACON_ON="yes"
MESH_EN="no"
MESH_NODE_IP=""
MESH_NODE_CALL=""
MESH_NODE_PORT="1799"
ini_value() {  # ini_value <section> <key>: value of an existing gnos.ini (exit 1 if missing)
    python3 - "$HOME/.config/gnos-ng/gnos.ini" "$1" "$2" 2>/dev/null <<'PY'
import configparser, sys
cp = configparser.ConfigParser(interpolation=None, strict=False)
cp.read(sys.argv[1], encoding="utf-8-sig")
if not cp.has_option(sys.argv[2], sys.argv[3]):
    sys.exit(1)
print(cp.get(sys.argv[2], sys.argv[3]).strip())
PY
}

# ---------------------------------------------------------------- BBS (mail server)
# All mail goes via the BBS (mailforwarder), reached in the mesh via its
# node (mailforwarder_node) and on HF under its own callsign
# (mailforwarder_hf).  Default: DB0SEP-2 (HF DL4QB-2) via DB0SEP-12.
# Feste Vorgabe im Setup (keine interaktive Abfrage); vorhandene Werte aus
# einer alten gnos.ini bleiben unveraendert erhalten.
SMTP_GATEWAY=""
if OLD_GW="$(ini_value smtp gateway)"; then
    SMTP_GATEWAY="$OLD_GW"
fi
if [ "$BBS_ALL" = no ]; then
    MAILFWD=""
    MAILFWD_HF=""
    MAILFWD_NODE=""
else
    if [ "$BBS_CALL_GIVEN" != yes ] && OLD_FWD="$(ini_value smtp mailforwarder)"; then
        BBS_CALL="$OLD_FWD"
    fi
    if [ "$BBS_HF_GIVEN" != yes ] && OLD_HF="$(ini_value smtp mailforwarder_hf)"; then
        BBS_HF="$OLD_HF"
    fi
    if [ "$BBS_NODE_GIVEN" != yes ] && OLD_NODE="$(ini_value smtp mailforwarder_node)"; then
        BBS_NODE="$OLD_NODE"
    fi
    MAILFWD="$(echo "$BBS_CALL" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
    MAILFWD_HF="$(echo "$BBS_HF" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
    MAILFWD_NODE="$(echo "$BBS_NODE" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
    [ -z "$MAILFWD" ] || valid_callsign "$MAILFWD" 7 || die "Invalid BBS callsign '$MAILFWD'."
    [ -z "$MAILFWD_HF" ] || valid_callsign "$MAILFWD_HF" 6 || die "Invalid BBS HF callsign '$MAILFWD_HF'."
    [ -z "$MAILFWD_NODE" ] || valid_callsign "$MAILFWD_NODE" 7 || die "Invalid BBS node callsign '$MAILFWD_NODE'."
fi
if [ -n "$MAILFWD" ]; then
    echo "  Mail via BBS $MAILFWD (HF $MAILFWD_HF, node $MAILFWD_NODE)"
else
    echo "  Mail via BBS: off (own delivery)"
fi

# ---------------------------------------------------------------- radio detection
# Ask an Icom radio for model and frequency (read only); the answer presets the
# radio ports, the CAT device and the Hamlib model.
AUDIO_LABEL=""
RADIO_FREQ=""
RADIO_NAME=""
RADIO_ADDR=""
RADIO_DATAMOD=""
RADIO_USBSEND=""
RIG_ADDR="127.0.0.1:4532"   # rigctld that gnos, Direwolf and Mercury use
SHARED_RIG=no               # yes: rigctld of another program, gnos shares it
BUSY_DEVICES=()             # serial ports held by foreign rigctld (not probed)
BUSY_REAL=()                # the same ports, resolved (readlink -f)
is_busy() {
    local real b
    real="$(readlink -f "$1" 2>/dev/null || echo "$1")"
    for b in "${BUSY_REAL[@]}"; do
        [ "$b" = "$real" ] && return 0
    done
    return 1
}
# A running gnos holds the sound card and the radio: stop it first.
gnos_pids() { pgrep -f 'python3 -m gnos_ng --config' 2>/dev/null || true; }
if [ "$CHECK_ONLY" != yes ] && [ -n "$(gnos_pids)" ]; then
    echo "gnos is running at the moment; it holds the sound card and the radio."
    if confirm "Close gnos now?"; then
        kill $(gnos_pids) 2>/dev/null || true
        for _ in $(seq 1 20); do
            [ -n "$(gnos_pids)" ] || break
            sleep 0.5
        done
    else
        warn "Close gnos yourself, otherwise the tests below fail."
    fi
fi

if [ "$MESH_ONLY" != yes ] && [ "$CHECK_ONLY" != yes ]; then
    say "Looking for the radio (CAT)"
    # a rigctld of an earlier setup would hold the serial port
    if systemctl is-active --quiet rigctld-gnos.service 2>/dev/null; then
        $SUDO systemctl stop rigctld-gnos.service || true
    fi
    # A rigctld of another program (e.g. a service of the user) holds its
    # serial port. rigctld serves several clients: gnos shares it instead of
    # stopping it; the other program is not touched and its port is never
    # opened by the setup.
    SERIAL_GIVEN=no
    [ -n "$SERIAL" ] && SERIAL_GIVEN=yes
    SHARED_OUT="$(cd "$HERE" && python3 -m gnos_ng.rigdetect --shared 2>>"$SETUP_LOG" || true)"
    dbg "foreign rigctld: $(echo "$SHARED_OUT" | tr '\n' ' ')"
    SH_ADDR=""; SH_DEVICE=""; SH_REAL=""; SH_BAUD=""; SH_MODEL=""; SH_NAME=""; SH_FREQ=""
    while IFS='=' read -r key value; do
        case "$key" in
            BUSY) BUSY_DEVICES+=(--skip "$value")
                  BUSY_REAL+=("$(readlink -f "$value" 2>/dev/null || echo "$value")") ;;
            SHARED_ADDR) SH_ADDR="$value" ;;
            SHARED_DEVICE) SH_DEVICE="$value" ;;
            SHARED_REAL) SH_REAL="$value" ;;
            SHARED_BAUD) SH_BAUD="$value" ;;
            SHARED_MODEL) SH_MODEL="$value" ;;
            SHARED_NAME) SH_NAME="$value" ;;
            SHARED_FREQ) SH_FREQ="$value" ;;
        esac
    done <<<"$SHARED_OUT"
    # without this group the serial port of the radio cannot be opened
    if ! id -nG | tr ' ' '\n' | grep -qx dialout; then
        warn "User $(id -un) is not in group dialout: sudo usermod -aG dialout $(id -un), then log in again."
    fi
    # CI-V search on the free ports only
    DETECT_ARGS=("${BUSY_DEVICES[@]}")
    [ "$SERIAL_GIVEN" = yes ] && DETECT_ARGS=(--device "$SERIAL")
    DETECTED=""
    if [ "$SERIAL_GIVEN" != yes ] || ! is_busy "$SERIAL"; then
        DETECTED="$(cd "$HERE" && python3 -m gnos_ng.rigdetect "${DETECT_ARGS[@]}" 2>>"$SETUP_LOG" || true)"
    fi
    dbg "detected: $(echo "$DETECTED" | tr '\n' ' ')"
    DET_NAME="$(sed -n 's/^NAME=//p' <<<"$DETECTED")"
    DET_DEVICE="$(sed -n 's/^DEVICE=//p' <<<"$DETECTED")"
    # offer the running rigctld only for the radio the user means:
    # with --serial only when it is that rigctld's port
    OFFER_SHARE=no
    if [ -n "$SH_ADDR" ]; then
        if [ "$SERIAL_GIVEN" != yes ]; then
            OFFER_SHARE=yes
        elif [ -n "$SH_REAL" ] && [ "$(readlink -f "$SERIAL")" = "$SH_REAL" ]; then
            OFFER_SHARE=yes
        fi
    fi
    if [ "$OFFER_SHARE" = yes ]; then
        echo "Found: $SH_NAME via the running rigctld $SH_ADDR (${SH_DEVICE:-?}), $((SH_FREQ / 1000)) kHz"
        echo "  This rigctld belongs to another program; gnos can use it as well,"
        echo "  it keeps running and is not changed."
        SHARE=no
        if [ -n "$DET_NAME" ]; then
            # a free radio as well: unattended never takes another program's radio
            echo "  Also found: $DET_NAME on $DET_DEVICE (free)."
            if [ "$ASSUME_YES" != yes ] && [ -t 0 ] && \
                    confirm "Use the running rigctld (n = $DET_NAME on $DET_DEVICE)?"; then
                SHARE=yes
            fi
        elif confirm "Use this rigctld for gnos?"; then
            SHARE=yes
        fi
        if [ "$SHARE" = yes ]; then
            SHARED_RIG=yes
            RIG_ADDR="$SH_ADDR"
            [ -n "$SH_DEVICE" ] && SERIAL="$SH_DEVICE"
            [ -n "$SH_BAUD" ] && SERIAL_BAUD="$SH_BAUD"
            [ "$RIG_MODEL_GIVEN" = yes ] || [ -z "$SH_MODEL" ] || RIG_MODEL="$SH_MODEL"
            RADIO_NAME="$SH_NAME"
            RADIO_FREQ="$SH_FREQ"
            DETECTED=""
            dbg "sharing rigctld $RIG_ADDR (device $SERIAL, model $RIG_MODEL)"
        fi
    elif [ "${#BUSY_REAL[@]}" -gt 0 ] && [ -z "$SH_ADDR" ]; then
        warn "Another rigctld holds ${BUSY_REAL[*]} but does not answer; that port is left alone."
    fi
    while IFS='=' read -r key value; do
        case "$key" in
            DEVICE) SERIAL="$value" ;;
            BAUD) SERIAL_BAUD="$value" ;;
            MODEL) [ "$RIG_MODEL_GIVEN" = yes ] || [ "$value" = 0 ] || RIG_MODEL="$value" ;;
            NAME) RADIO_NAME="$value" ;;
            ADDR) RADIO_ADDR="$value" ;;
            FREQ) RADIO_FREQ="$value" ;;
            DATAMOD) RADIO_DATAMOD="$value" ;;
            USBSEND) RADIO_USBSEND="$value" ;;
        esac
    done <<<"$DETECTED"
    if [ "$SHARED_RIG" = yes ]; then
        echo "  Icom menu (DATA MOD / USB SEND) not checked: the radio is in use by the rigctld."
    elif [ -n "$RADIO_NAME" ]; then
        echo "Found: $RADIO_NAME via the USB cable, $((RADIO_FREQ / 1000)) kHz"
        dbg "radio on $SERIAL at $SERIAL_BAUD baud"
    else
        warn "No Icom or Yaesu radio answered over CAT - no problem: choose your radio by hand; the PTT test follows."
    fi
    # Yaesu mit unbekannter Kennung: kein Hamlib-Modell, Auswahl von Hand
    if [ "$RADIO_ADDR" = yaesu ] && [ "$RIG_MODEL_GIVEN" != yes ] \
            && grep -qx 'MODEL=0' <<<"$DETECTED"; then
        warn "$RADIO_NAME is not in the list; please choose the radio by hand."
        RADIO_NAME=""; SERIAL=""; RADIO_ADDR=""; RADIO_FREQ=""
    fi
    # Icom menu settings (model-specific CI-V items): DATA MOD and USB SEND
    DATA_USB_OK="no"
    case "${RADIO_ADDR:-}" in
        A4) DATA_USB_OK="no"; [ "$RADIO_DATAMOD" = 1 ] || [ "$RADIO_DATAMOD" = 2 ] && DATA_USB_OK="yes" ;; # IC-705
        A2) DATA_USB_OK="no"; [ "$RADIO_DATAMOD" = 3 ] || [ "$RADIO_DATAMOD" = 4 ] && DATA_USB_OK="yes" ;; # IC-9700
        88) DATA_USB_OK="no"; [ "$RADIO_DATAMOD" = 3 ] && DATA_USB_OK="yes" ;;                              # IC-7100
        94) DATA_USB_OK="no"; [ "$RADIO_DATAMOD" = 3 ] || [ "$RADIO_DATAMOD" = 4 ] && DATA_USB_OK="yes" ;; # IC-7300
        98) DATA_USB_OK="no"; [ "$RADIO_DATAMOD" = 3 ] || [ "$RADIO_DATAMOD" = 4 ] && DATA_USB_OK="yes" ;; # IC-7610
    esac
    if [ -n "$RADIO_DATAMOD" ] && [ "$RADIO_DATAMOD" != -1 ] && [ "$DATA_USB_OK" != yes ]; then
        warn "DATA MOD is not USB. On the ${RADIO_NAME:-Icom}: MENU > SET > Connectors > MOD Input > DATA MOD = USB"
        if [ "$ASSUME_YES" = yes ] || { [ -t 0 ] && confirm "Set DATA MOD to USB now?"; }; then
            if (cd "$HERE" && python3 -m gnos_ng.rigdetect --set-datamod-usb \
                    "$SERIAL" "$SERIAL_BAUD" "$RADIO_ADDR") >>"$SETUP_LOG" 2>&1; then
                echo "  DATA MOD is now USB."
            else
                warn "Could not change it; please set it in the radio menu."
            fi
        fi
    fi
    if [ "$RADIO_USBSEND" = 0 ]; then
        warn "USB SEND is OFF (needed only for PTT over a serial line). On the ${RADIO_NAME:-Icom}: MENU > SET > Connectors > USB SEND/Keying > USB SEND = USB (B) RTS"
    fi
fi
# No Icom answered: ask which radio is connected (beginners know the name,
# not Hamlib numbers or ttyUSB devices).
port_list() {
    (cd "$HERE" && python3 -m gnos_ng.hwdetect serial ${1:+--card "$1"} 2>>"$SETUP_LOG") || true
}
cat_answers() {   # device baud model
    timeout 6 rigctl -m "$3" -r "$1" -s "$2" f 2>/dev/null | grep -E "^[0-9]+$" | tail -n 1
}
choose_radio() {
    local answer names models i dev label near freq baud devs=() labels=() digirig_idx default_num
    names=("Icom IC-7100" "Icom IC-7300" "Icom IC-705" "Icom IC-9700" "Icom IC-7610"
           "Yaesu FT-991 / FT-991A" "Yaesu FT-891" "Yaesu FT-710" "Yaesu FT-818"
           "Kenwood TS-590S" "Kenwood TS-590SG" "Kenwood TS-890S" "Kenwood TS-2000"
           "Xiegu G90")
    models=(3070 3073 3085 3081 3078 1035 1036 1049 1041 2031 2037 2041 2014 3088)
    # Digirig Lite (CM108-GPIO-PTT, kein CAT-Kabel) als zusaetzliche Auswahl.
    digirig_idx=$(( ${#names[@]} + 1 ))
    echo "Which radio is connected?"
    for i in "${!names[@]}"; do printf '  %2d) %s\n' "$((i + 1))" "${names[$i]}"; done
    printf '  %2d) Digirig Lite (USB interface, no CAT cable)\n' "$digirig_idx"
    echo "   0) another radio or no CAT cable (PTT via interface or VOX)"
    default_num=0
    if [ -n "$CM108_HID" ]; then
        echo "USB interface found: $CM108_NAME (PTT via $CM108_HID, GPIO ${CM108_GPIO:-3})"
        if [ "$CM108_IS_DIGIRIG" = yes ]; then
            default_num=$digirig_idx
        else
            echo "  (a CM108 sound interface; choose number $digirig_idx if it is your radio interface without CAT cable)"
        fi
    fi
    read -r -p "Number [$default_num]: " answer || answer=$default_num
    answer="${answer:-$default_num}"      # Enter nimmt die angezeigte Vorgabe
    # Digirig Lite: keine CAT-Suche ("Asking the radio on every USB port"),
    # PTT kommt spaeter ueber den CM108-GPIO.
    if [[ "${answer:-0}" =~ ^[0-9]+$ ]] && [ "${answer:-0}" = "$digirig_idx" ]; then
        NO_CAT=yes
        RADIO_NAME="Digirig Lite"
        return 0
    fi
    if ! [[ "${answer:-0}" =~ ^[0-9]+$ ]] || [ "${answer:-0}" -lt 1 ] \
            || [ "${answer:-0}" -gt "${#names[@]}" ]; then
        read -r -p "Hamlib model number of your radio (empty = no CAT): " answer || answer=""
        if ! [[ "$answer" =~ ^[0-9]+$ ]]; then NO_CAT=yes; return 0; fi
        RIG_MODEL="$answer"; RADIO_NAME="radio (Hamlib $answer)"
    else
        RIG_MODEL="${models[$((answer - 1))]}"; RADIO_NAME="${names[$((answer - 1))]}"
    fi
    RIG_MODEL_GIVEN=yes
    while IFS=$'\t' read -r dev label near; do
        [ -n "$dev" ] || continue
        is_busy "$dev" && continue
        devs+=("$dev"); labels+=("$label")
    done < <(port_list)
    if [ ${#devs[@]} -eq 0 ]; then
        warn "No USB serial port found. Is the cable plugged in and the radio on?"
        NO_CAT=yes; return 0
    fi
    echo "  Asking the radio on every USB port ..."
    for dev in "${devs[@]}"; do
        for baud in 19200 38400 9600 4800 115200; do
            freq="$(cat_answers "$dev" "$baud" "$RIG_MODEL" || true)"
            if [ -n "$freq" ]; then
                SERIAL="$dev"; SERIAL_BAUD="$baud"; RADIO_FREQ="$freq"
                echo "Found: $RADIO_NAME on $dev ($baud baud), $((freq / 1000)) kHz"
                return 0
            fi
        done
    done
    warn "The radio does not answer (cable, radio switched on, CAT baud rate in the radio menu?)."
    for i in "${!devs[@]}"; do echo "  $((i + 1))) ${labels[$i]}"; done
    read -r -p "CAT port (number, empty = no CAT): " answer || answer=""
    if [[ "$answer" =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "${#devs[@]}" ]; then
        SERIAL="${devs[$((answer - 1))]}"
        read -r -p "CAT baud rate [19200]: " baud || baud=""
        SERIAL_BAUD="${baud:-19200}"
    else
        NO_CAT=yes
    fi
}
# Digirig Lite/CM108 ohne CAT: im nichtinteraktiven Lauf automatisch uebernehmen
# (keine Frage), sofern der Modus nicht MeshCom/Hamnet-only ist.  Interaktiv
# bietet choose_radio das Interface als Vorgabe an.
if [ "$MESH_ONLY" != yes ] && [ "$CHECK_ONLY" != yes ] && [ -z "$RADIO_NAME" ] \
        && [ "$SHARED_RIG" != yes ] && [ -z "$SERIAL" ] \
        && { [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; } \
        && [ "$CM108_IS_DIGIRIG" = yes ]; then
    NO_CAT=yes
    RADIO_NAME="Digirig Lite"
    echo "Digirig Lite found: $CM108_NAME (PTT via $CM108_HID, GPIO ${CM108_GPIO:-3})"
fi
if [ "$MESH_ONLY" != yes ] && [ "$CHECK_ONLY" != yes ] && [ -z "$RADIO_NAME" ] \
        && [ "$SHARED_RIG" != yes ] && [ -z "$SERIAL" ] \
        && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
    choose_radio
fi

# preselection of the radio ports from the frequency
PORTS_SUGGEST=vhf
if [ -n "$RADIO_FREQ" ] && [ "$RADIO_FREQ" -lt 30000000 ]; then
    PORTS_SUGGEST=hf
fi

# ---------------------------------------------------------------- radio ports
# Full profile only: which radios/modems does this station drive?  MeshCom
# clients have no radio; hf keeps the old single-Mercury setup unchanged.
if [ "$MESH_ONLY" = yes ]; then
    PORTS=hf
fi
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" = ask ]; then
    if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
        # unattended: follow the radio, without one keep the old default;
        # ohne CAT (Digirig Lite/CM108) nur VHF/UHF (Direwolf)
        if [ -n "$RADIO_FREQ" ]; then PORTS="$PORTS_SUGGEST"
        elif [ "$NO_CAT" = yes ]; then PORTS=vhf
        else PORTS=hf; fi
    else
        if [ "$PORTS_SUGGEST" = hf ]; then PORTS_NUM=1; else PORTS_NUM=2; fi
        echo "Radio ports:"
        if [ "$NO_CAT" = yes ]; then
            echo "  1) HF only (Mercury) - shortwave, or SSB on VHF (no CAT: VHF/UHF only)"
        else
            echo "  1) HF only (Mercury) - shortwave, or SSB on VHF"
        fi
        echo "  2) VHF/UHF only (Direwolf, AX.25 1200/2400 Bd)"
        echo "  experts: 3) HF and VHF on two radios"
        echo "           4) One radio for HF and VHF (CAT chooses the modem)"
        read -r -p "Choice [default $PORTS_NUM]: " answer
        case "${answer:-$PORTS_NUM}" in
            1|h|hf) PORTS=hf ;;
            3|b|both) PORTS=both ;;
            4|a|auto) PORTS=auto ;;
            *) PORTS=vhf ;;
        esac
    fi
    dbg "radio ports: $PORTS (suggested $PORTS_SUGGEST)"
fi
# Mercury (HF) comes as a Debian 13 package and needs libc6 2.38; on Debian 12
# apt fails with unmet dependencies.  Say so and offer VHF/UHF only.
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" != vhf ] && ! command -v mercury >/dev/null 2>&1; then
    LIBC_V="$(dpkg-query -W -f='${Version}' libc6 2>/dev/null || true)"
    if [ -n "$LIBC_V" ] && ! dpkg --compare-versions "$LIBC_V" ge 2.38; then
        warn "Mercury (shortwave) cannot be installed on this system: it needs"
        warn "Debian 13 (Trixie) with libc6 2.38; found libc6 $LIBC_V."
        echo "  Possible here: VHF/UHF only (Direwolf, AX.25) or the MeshCom client." >&2
        if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
            die "Use --ports vhf or --mesh-only, or upgrade to Debian 13."
        fi
        confirm "Continue with VHF/UHF only (Direwolf, no shortwave)?" \
            || die "Aborted. For shortwave please upgrade to Debian 13."
        PORTS=vhf
        dbg "radio ports changed to vhf: no Mercury for libc6 $LIBC_V"
    fi
fi
# AX.25 speed of Direwolf (VHF/UHF): default 2400 Bd QPSK (decision of the
# operator 28.11.2026); 1200 Bd AFSK is what classic packet stations speak.
# Both stations need the same speed.
# Both always send with FX.25 (forward error correction; plain AX.25 stations
# still decode the frames).  Measured 28.11.2026 Pi 5 + IC-9700 <-> IC-7100.
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" != hf ] && [ "$AX25_BAUD" = ask ]; then
    if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
        AX25_BAUD=2400
    else
        echo "AX.25 speed (Direwolf, always with FX.25); the other station needs the same:"
        echo "  1) 1200 Bd AFSK - classic packet stations"
        echo "  2) 2400 Bd QPSK - standard for gnos, about 1.7x faster"
        read -r -p "Choice [default 2]: " answer
        case "${answer:-2}" in
            1|1200) AX25_BAUD=1200 ;;
            *) AX25_BAUD=2400 ;;
        esac
    fi
fi
[ "$AX25_BAUD" = ask ] && AX25_BAUD=2400
case "$AX25_BAUD" in
    1200|2400) ;;
    *) die "--ax25-baud must be 1200 or 2400 (got: $AX25_BAUD)" ;;
esac
dbg "AX.25 speed: $AX25_BAUD Bd with FX.25"
if [ "$MESH_ONLY" != yes ] && [ "$PORTS" = vhf ]; then
    # A Direwolf-only station needs no Mercury at all.
    TRANSPORT="none"
fi

# ---------------------------------------------------------- own MeshCom node
# Gehoert zu beiden Installationsarten (MeshCom ist auch mit Funk der
# Ersatzweg fuer Mail); frueher fragte nur der MeshCom-Zweig danach.
say "Your MeshCom node"
[ -n "$MESH_IP" ] || MESH_IP="$(ini_value meshcom node_ip || true)"
[ -n "$MESH_CALL" ] || MESH_CALL="$(ini_value meshcom node_call || true)"
[ -n "$MESH_PORT" ] || MESH_PORT="$(ini_value meshcom port || true)"
[ -n "$MESH_PORT" ] || MESH_PORT="1799"
if [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
    echo "  Your own MeshCom node: its EXTUDP must point to this computer"
    echo "  (a node delivers to one IP only)."
    if [ "$MESH_ONLY" = yes ] && [ "$HAMNET_ONLY" != yes ]; then
        while :; do
            read -r -p "IP of YOUR MeshCom node [$MESH_IP]: " answer
            MESH_IP="${answer:-$MESH_IP}"
            [ -n "$MESH_IP" ] && break
        done
    else
        echo "  Without a node there are no MeshCom windows and no MeshCom mail."
        read -r -p "IP of YOUR MeshCom node (Enter = ${MESH_IP:-no MeshCom}, - = none): " answer
        MESH_IP="${answer:-$MESH_IP}"
        [ "$MESH_IP" = "-" ] && MESH_IP=""
    fi
    if [ -n "$MESH_IP" ]; then
        MESH_CALL="$(ask_callsign "Callsign of YOUR MeshCom node (e.g. DF4QB-1)" "$MESH_CALL" 7 no)"
        while :; do
            read -r -p "UDP receive port for MeshCom node (default 1799; TX stays 1799) [$MESH_PORT]: " answer
            cand="${answer:-$MESH_PORT}"
            if [[ "$cand" =~ ^[0-9]+$ ]] && [ "$cand" -ge 1 ] && [ "$cand" -le 65535 ]; then
                MESH_PORT="$cand"
                break
            fi
            warn "Invalid UDP port '$cand' (1..65535)."
        done
    fi
fi
if ! [[ "$MESH_PORT" =~ ^[0-9]+$ ]] || [ "$MESH_PORT" -lt 1 ] || [ "$MESH_PORT" -gt 65535 ]; then
    die "Invalid MeshCom UDP port '$MESH_PORT' (must be 1..65535)."
fi
if { [ "$MESH_ONLY" = yes ] && [ "$HAMNET_ONLY" != yes ]; } || [ -n "$MESH_IP" ]; then
    MESH_EN="yes"
    [ -n "$MESH_IP" ] || warn "No node IP given (--node-ip); set [meshcom] node_ip later."
    [ -n "$MESH_CALL" ] || warn "No node callsign given (--node-call); gnos learns it from the node."
    MESH_NODE_IP="$MESH_IP"
    MESH_NODE_CALL="$(echo "$MESH_CALL" | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
    MESH_NODE_PORT="$MESH_PORT"
    if [ -n "$MESH_NODE_CALL" ] && ! valid_callsign "$MESH_NODE_CALL" 7; then
        die "Invalid MeshCom node callsign '$MESH_NODE_CALL' (must contain letters and a digit, e.g. DF4QB-1)."
    fi
    echo "  Node ${MESH_NODE_CALL:-?} (${MESH_NODE_IP:-?}), UDP RX port ${MESH_NODE_PORT}; point EXTUDP of the node to this computer."
else
    MESH_NODE_PORT="$MESH_PORT"
    echo "  No MeshCom (add the node later by running the setup again)."
fi

# ---------------------------------------------------------------- HAMNET
# Port "hamnet": AX.25 over KISS/TCP to the central station (CSL), as if by
# radio.  Hamnet only = no radio interface at all.
if [ "$HAMNET" = ask ]; then
    if [ "$HAMNET_ONLY" = yes ]; then
        HAMNET=yes
    elif [ "$MESH_ONLY" != yes ]; then
        if [ "$ASSUME_YES" != yes ] && [ -t 0 ]; then
            read -r -p "Add HAMNET port (central station over TCP/IP)? [y/N] " answer
            case "${answer,,}" in y|yes|j|ja) HAMNET=yes ;; *) HAMNET=no ;; esac
        else
            HAMNET=no
        fi
    else
        HAMNET=no
    fi
fi
if [ "$HAMNET" = yes ]; then
    say "HAMNET: connection to the central station"
    [ -n "$HAMNET_KEY" ] || HAMNET_KEY="$(ini_value port:hamnet secret || true)"
    if [ "$HAMNET_ONLY" = yes ] && [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
        read -r -p "Address of the central station [$HAMNET_HOST]: " answer
        HAMNET_HOST="${answer:-$HAMNET_HOST}"
        read -r -p "TCP port [$HAMNET_PORT]: " answer
        HAMNET_PORT="${answer:-$HAMNET_PORT}"
        if [ -n "$HAMNET_KEY" ]; then
            read -r -s -p "HAMNET key (optional; Enter = keep existing, - = none): " answer
        else
            read -r -s -p "HAMNET key (optional - only if the server requires one; empty = none): " answer
        fi
        echo
        if [ "$answer" = "-" ]; then
            HAMNET_KEY=""
        elif [ -n "$answer" ]; then
            HAMNET_KEY="$answer"
        fi
    fi
    [[ "$HAMNET_PORT" =~ ^[0-9]+$ ]] || die "Invalid HAMNET port '$HAMNET_PORT'."
    echo "  Checking $HAMNET_HOST:$HAMNET_PORT (name, HAMNET, gnos) ..."
    if [ -n "$HAMNET_KEY" ]; then
        HAMNET_CHECK="$(cd "$HERE" && GNOS_HAMNET_SECRET="$HAMNET_KEY" python3 -m gnos_ng.hamnet check "$HAMNET_HOST" "$HAMNET_PORT" --call "$CALL" 2>>"$SETUP_LOG")" \
            && HAMNET_OK=yes || HAMNET_OK=no
    else
        HAMNET_CHECK="$(cd "$HERE" && python3 -m gnos_ng.hamnet check "$HAMNET_HOST" "$HAMNET_PORT" --call "$CALL" 2>>"$SETUP_LOG")" \
            && HAMNET_OK=yes || HAMNET_OK=no
    fi
    dbg "hamnet check: $(echo "$HAMNET_CHECK" | tr '\n' ' ')"
    while read -r level text; do
        [ -n "$level" ] || continue
        case "$level" in
            OK) echo "  OK    $text" ;;
            WARN) warn "$text" ;;
            *) warn "$text" ;;
        esac
    done <<<"$HAMNET_CHECK"
    if [ "$HAMNET_OK" = yes ]; then
        echo "  HAMNET: the central station answers."
    else
        warn "HAMNET not reachable."
    fi
fi

if [ "$MESH_ONLY" = yes ]; then
    if [ "$HAMNET_ONLY" = yes ]; then say "Hamnet only: no radio, Mercury or rigctld"
    else say "MeshCom only: no radio, Mercury or rigctld"; fi
    TRANSPORT="none"
    BEACON_ON="no"
else
# ---------------------------------------------------------------- apt / Mercury
if [ "$PORTS" != vhf ]; then
say "Setting up the Mercury repository"
if ! grep -rqs "debian.hermes.radio" /etc/apt/sources.list /etc/apt/sources.list.d/; then
    wget -qO- --timeout=30 https://debian.hermes.radio/hermes/hermes.key \
        | gpg --dearmor | $SUDO tee /etc/apt/trusted.gpg.d/hermes.gpg >/dev/null
    echo "deb [arch=$(dpkg --print-architecture)] http://debian.hermes.radio/hermes trixie main" \
        | $SUDO tee /etc/apt/sources.list.d/hermes.list >/dev/null
fi
$SUDO apt-get update -qq
apt_quiet install -y mercury alsa-utils libhamlib-utils

say "Mercury version"
mercury -V 2>&1 | tail -n 1 || true
else
say "VHF/UHF only: Mercury is not installed"
# Direwolf needs ALSA and Hamlib helpers as well.
$SUDO apt-get update -qq
apt_quiet install -y alsa-utils libhamlib-utils
fi

# ---------------------------------------------------------------- Direwolf
# Direwolf is in Debian/Ubuntu/Mint.  It is the modem for vhf, both and auto;
# hf keeps the old Mercury-only setup.
if [ "$PORTS" != hf ]; then
    say "Direwolf (AX.25 modem)"
    if command -v direwolf >/dev/null 2>&1; then
        echo "  Found: $(command -v direwolf)"
    else
        if confirm "Install Direwolf via apt?"; then
            apt_quiet install -y direwolf
        else
            die "Direwolf is needed for the selected radio ports."
        fi
    fi
fi

# ---------------------------------------------------------------- detection
detect_serial() {
    local cand
    for cand in /dev/ttyUSB* /dev/ttyACM* /dev/serial/by-id/*; do
        [ -e "$cand" ] || continue
        is_busy "$cand" && continue   # held by another program's rigctld
        if timeout 5 rigctl -m "$RIG_MODEL" -r "$cand" -s "$SERIAL_BAUD" f \
                >/dev/null 2>&1; then
            echo "$cand"; return 0
        fi
    done
    return 1
}

detect_audio() {
    local num id
    while read -r num id; do
        case "$id" in
            vc4hdmi*|HDMI*) continue ;;
        esac
        if arecord -D "plughw:CARD=$id,DEV=0" -f S16_LE -r 8000 -c 1 -d 1 \
                /dev/null >/dev/null 2>&1; then
            echo "plughw:CARD=$id,DEV=0"; return 0
        fi
    done < <(LC_ALL=C arecord -l 2>/dev/null | sed -n 's/^card \([0-9]*\): \([^ ]*\) \[.*/\1 \2/p')
    return 1
}

detect_audio_except() {
    local skip="$1" num id
    while read -r num id; do
        case "$id" in
            vc4hdmi*|HDMI*) continue ;;
        esac
        [ "plughw:CARD=$id,DEV=0" = "$skip" ] && continue
        if arecord -D "plughw:CARD=$id,DEV=0" -f S16_LE -r 8000 -c 1 -d 1 \
                /dev/null >/dev/null 2>&1; then
            echo "plughw:CARD=$id,DEV=0"; return 0
        fi
    done < <(LC_ALL=C arecord -l 2>/dev/null | sed -n 's/^card \([0-9]*\): \([^ ]*\) \[.*/\1 \2/p')
    return 1
}

# sound cards with a plain description and a recording test, best first;
# the radio's own sound card is recognised by the common USB hub with CAT
sound_list() {
    (cd "$HERE" && python3 -m gnos_ng.hwdetect sound ${SERIAL:+--cat "$SERIAL"} \
        ${RADIO_NAME:+--radio "$RADIO_NAME"} 2>>"$SETUP_LOG") || true
}
SOUND_ROWS=""
suggest_audio() {
    local first score
    # Digirig Lite/CM108: dessen Soundkarte (zum HID gehoerende ALSA-Karte)
    # zuerst vorschlagen; der Nutzer kann sie weiterhin aendern.
    if [ -n "$CM108_HID" ] && [ -n "$CM108_CARD" ] \
            && arecord -D "plughw:CARD=$CM108_CARD,DEV=0" -f S16_LE -r 8000 -c 1 -d 1 \
                /dev/null >/dev/null 2>&1; then
        echo "plughw:CARD=$CM108_CARD,DEV=0"; return 0
    fi
    first="$(head -n 1 <<<"$SOUND_ROWS")"
    score="$(cut -f4 <<<"$first")"
    if [ -n "$first" ] && [ "${score:-0}" -ge 20 ]; then
        cut -f1 <<<"$first"; return 0
    fi
    detect_audio
}

# show the cards by name and let the user confirm or change the suggestion
choose_audio() {
    local suggestion="$1" answer ids=() dev text result score n=0 default=""
    echo "Sound cards of this computer:" >&2
    while IFS=$'\t' read -r dev text result score; do
        [ -n "$dev" ] || continue
        n=$((n + 1)); ids+=("$dev")
        [ "$dev" = "$suggestion" ] && default="$n"
        printf '  %d) %s\n       test: %s   [%s]\n' "$n" "$text" "${result:-not tested}" "$dev" >&2
    done <<<"$SOUND_ROWS"
    [ "$n" -gt 0 ] || echo "  (none found)" >&2
    read -r -p "Sound card of the radio, Enter accepts the suggestion [${default:-$suggestion}]: " answer
    answer="${answer:-${default:-$suggestion}}"
    if [[ "$answer" =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "$n" ]; then
        echo "${ids[$((answer - 1))]}"
    else
        echo "$answer"
    fi
}

CAT_OK=yes
if [ "$NO_CAT" = yes ]; then
    CAT_OK=no
    if [ "$PORTS" != vhf ]; then
        die "Without CAT only VHF/UHF (Direwolf) is possible: choose VHF/UHF or connect the CAT cable."
    fi
fi
# a shared rigctld needs no serial port of its own (gnos talks to RIG_ADDR)
if [ "$CAT_OK" = yes ]; then
if [ "$SHARED_RIG" != yes ] && [ -z "$SERIAL" ]; then
    say "Looking for the CAT interface"
    if SERIAL="$(detect_serial)"; then
        echo "Found: $SERIAL (CI-V answers)"
    else
        warn "No answering CAT interface found."
        echo "Available serial devices:"
        ls /dev/serial/by-id/ 2>/dev/null || ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null || true
        if [ "$PORTS" = auto ]; then
            die "modem = auto needs a CAT/rigctld interface."
        fi
        if [ "$PORTS" = vhf ]; then
            # without a terminal read fails; set -e ended the setup silently
            read -r -p "CAT device (empty = serial PTT for Direwolf): " SERIAL || SERIAL=""
            [ -n "$SERIAL" ] || CAT_OK=no
        else
            read -r -p "Enter the CAT device (e.g. /dev/ttyUSB0): " SERIAL \
                || die "No CAT interface found; give it with --serial."
        fi
    fi
fi
fi
if [ "$CAT_OK" = yes ] && [ "$SHARED_RIG" != yes ]; then
    [ -e "$SERIAL" ] || die "CAT device does not exist: $SERIAL"
    # two rigctld on one CI-V port disturb each other (CAT errors, PTT)
    if is_busy "$SERIAL"; then
        warn "$SERIAL is held by the rigctld of another program; gnos does not stop it."
        if [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
            die "Use that rigctld (run the setup without --serial) or stop the other program first."
        fi
        confirm "Install an own rigctld on the same port anyway?" || die "Aborted."
    fi
fi

if [ -z "$AUDIO" ]; then
    say "Looking for the sound card"
    echo "  Testing the sound cards (1 second each) ..."
    SOUND_ROWS="$(sound_list)"
    dbg "sound cards: $(tr '\t\n' ' ;' <<<"$SOUND_ROWS")"
    SUGGESTED="$(suggest_audio || true)"
    if [ "$ASSUME_YES" != yes ] && [ -t 0 ]; then
        AUDIO="$(choose_audio "$SUGGESTED")"
    else
        AUDIO="$SUGGESTED"
    fi
    [ -n "$AUDIO" ] && echo "Sound card: $AUDIO"
fi
[ -n "$AUDIO" ] || die "No audio device given."
AUDIO_LABEL="$(awk -F'\t' -v d="$AUDIO" '$1 == d {print $2; exit}' <<<"${SOUND_ROWS:-}")"
arecord -D "$AUDIO" -f S16_LE -r 8000 -c 1 -d 1 /dev/null >/dev/null 2>&1 \
    || die "Audio device does not work: $AUDIO"

# Two radios need two separate sound cards.  The same card must not be
# assigned to both ports (only modem = auto shares one card).
AUDIO2=""
if [ "$PORTS" = both ]; then
    say "Looking for the second sound card (VHF/Direwolf)"
    AUDIO2="$(detect_audio_except "$AUDIO" || true)"
    if [ -n "$AUDIO2" ]; then
        echo "Found: $AUDIO2"
    elif [ "$ASSUME_YES" = yes ] || [ ! -t 0 ]; then
        die "The 'both' mode needs a second sound card; use 'auto' for one radio."
    else
        warn "No second sound card found."
        arecord -l || true
        while :; do
            read -r -p "ALSA device for VHF/Direwolf: " AUDIO2
            [ -n "$AUDIO2" ] && [ "$AUDIO2" != "$AUDIO" ] && break
            warn "This sound card is already used by the HF port. Please choose another one."
        done
    fi
    if [ "$AUDIO2" = "$AUDIO" ]; then
        die "The same sound card cannot be used for HF and VHF; use 'auto' for one radio."
    fi
    arecord -D "$AUDIO2" -f S16_LE -r 8000 -c 1 -d 1 /dev/null >/dev/null 2>&1 \
        || die "Second audio device does not work: $AUDIO2"
fi

# ---------------------------------------------------------------- rigctld
RIGCTLD_OK=no
DIREWOLF_PTT=""
AUDIO_DW="$AUDIO"
if [ "$PORTS" = both ]; then
    AUDIO_DW="$AUDIO2"
fi
# own rigctld: first free TCP port from 4532 (another rigctld may use 4532)
free_rig_port() {
    python3 - <<'PYPORT'
import socket
port = 4532
while port < 4600:
    probe = socket.socket()
    # like rigctld: a closed connection in TIME_WAIT does not block the port
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", port))
        busy = False
    except OSError:
        busy = True
    finally:
        probe.close()
    if not busy:
        try:  # something on another address (0.0.0.0/::) answers?
            socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
            busy = True
        except OSError:
            pass
    if not busy:
        break
    port += 1
print(port)
PYPORT
}
# CM108-GPIO (Digirig Lite): PTT kurz tasten (1 s) und IMMER wieder freigeben
# (test_ptt_cm108 tut das im finally).  Fehler sind nie fatal; das Kommando
# kann in aelteren Staenden fehlen.
cm108_ptt_test() {
    (cd "$HERE" && python3 -c 'import sys; from gnos_ng import radiodetect; print(radiodetect.test_ptt_cm108(sys.argv[1], sys.argv[2]))' \
        "$CM108_HID" "${CM108_GPIO:-3}") 2>>"$SETUP_LOG" \
        || warn "Could not key the CM108 PTT line."
}
# /dev/hidrawN ist standardmaessig nur fuer root lesbar.  Eine udev-Regel gibt
# die Digirig-Geraete der Gruppe dialout (MODE 0660); setup.sh hat den Nutzer
# oben schon in dialout aufgenommen.  Im Testmodus wird nichts geschrieben.
cm108_udev_rule() {
    local rule="/etc/udev/rules.d/99-gnos-cm108.rules"
    local line='SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0d8c", MODE="0660", GROUP="dialout"'
    if ! id -nG | tr ' ' '\n' | grep -qx dialout; then
        warn "User $(id -un) is not in group dialout: sudo usermod -aG dialout $(id -un), then log in again."
    fi
    if [ "${GNOS_SETUP_TEST:-0}" = 1 ]; then
        warn "Would install a udev rule for the Digirig PTT device (skipped in test mode):"
        echo "  $rule: $line"
        return 0
    fi
    if [ -f "$rule" ] && grep -qF "$line" "$rule" 2>/dev/null; then
        echo "  udev rule already present: $rule"
        return 0
    fi
    echo "  Installing a udev rule so $(id -un) may use the Digirig PTT device ..."
    printf '%s\n' "# created by gnos-ng setup.sh (Digirig/CM108 PTT)" "$line" \
        | $SUDO tee "$rule" >/dev/null
    $SUDO udevadm control --reload-rules 2>/dev/null || true
    $SUDO udevadm trigger 2>/dev/null || true
    warn "Log out and in again (or replug the Digirig) so the new permission applies."
}
if [ "$CAT_OK" = yes ] && [ "$SHARED_RIG" = yes ]; then
    say "Using the running rigctld $RIG_ADDR (CAT/PTT)"
    # an own rigctld of an earlier setup would fight for the serial port
    if [ -f /etc/systemd/system/rigctld-gnos.service ]; then
        $SUDO systemctl disable --now rigctld-gnos.service >/dev/null 2>&1 || true
        echo "  rigctld-gnos.service of an earlier setup disabled."
    fi
    FREQ="$(LC_ALL=C rigctl -m 2 -r "$RIG_ADDR" f 2>/dev/null | grep -E "^[0-9]+$" | tail -n 1 || true)"
    [ -n "$FREQ" ] || die "CAT does not answer via rigctld ($RIG_ADDR)."
    echo "CAT OK, frequency: $FREQ Hz"
    RIGCTLD_OK=yes
    DIREWOLF_PTT="RIG 2 $RIG_ADDR"
elif [ "$CAT_OK" = yes ]; then
    say "Setting up rigctld (CAT/PTT)"
    RIG_PORT="$(free_rig_port)"
    RIG_ADDR="127.0.0.1:$RIG_PORT"
    [ "$RIG_PORT" = 4532 ] || echo "  Port 4532 is in use by another program: rigctld-gnos uses $RIG_PORT."
    $SUDO tee /etc/systemd/system/rigctld-gnos.service >/dev/null <<EOF
[Unit]
Description=Hamlib rigctld for gnos-ng
After=network.target

[Service]
ExecStart=/usr/bin/rigctld -m $RIG_MODEL -r $SERIAL -s $SERIAL_BAUD -T 127.0.0.1 -t $RIG_PORT
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable --now rigctld-gnos.service >/dev/null
    sleep 1
    # make sure the radio is receiving after rigctld opened the port
    rigctl -m 2 -r "$RIG_ADDR" T 0 >/dev/null 2>&1 || true
    FREQ="$(LC_ALL=C rigctl -m 2 -r "$RIG_ADDR" f 2>/dev/null | grep -E "^[0-9]+$" | tail -n 1 || true)"
    [ -n "$FREQ" ] || die "CAT does not answer via rigctld ($RIG_ADDR)."
    echo "CAT OK, frequency: $FREQ Hz"
    RIGCTLD_OK=yes
    DIREWOLF_PTT="RIG 2 $RIG_ADDR"
else
    say "No CAT: how does the computer switch the radio to transmit?"
    # Ein rigctld von einer frueheren Einrichtung (z. B. IC-9700) gehoert nicht
    # mehr dazu: stoppen, abschalten und die Unit entfernen, sonst kommt das alte
    # Funkgeraet bei jedem Start wieder (start.sh startet die Unit, wenn sie
    # existiert; Pi 19.12.2026).  Nicht im Testmodus.
    if [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ -f /etc/systemd/system/rigctld-gnos.service ]; then
        $SUDO systemctl disable --now rigctld-gnos.service >/dev/null 2>&1 || true
        $SUDO rm -f /etc/systemd/system/rigctld-gnos.service
        $SUDO systemctl daemon-reload >/dev/null 2>&1 || true
        echo "  rigctld-gnos.service of an earlier setup removed (this setup uses no CAT)."
    fi
    if [ -n "$CM108_HID" ]; then
        # Digirig Lite/CM108: PTT ueber den GPIO des USB-Interfaces, kein
        # serieller Port.  Direwolf: "PTT CM108 <gpio> <hidraw>".
        DIREWOLF_PTT="CM108 ${CM108_GPIO:-3} $CM108_HID"
        [ -e "$CM108_HID" ] || die "CM108 PTT device does not exist: $CM108_HID"
        if [ ! -w "$CM108_HID" ]; then
            warn "The CM108 PTT device $CM108_HID is not writable by $(id -un)."
            cm108_udev_rule
        fi
        if [ -t 0 ] && [ "$ASSUME_YES" != yes ] && [ "$PTT_TEST" = yes ] \
                && confirm "Test PTT now? The radio transmits for 1 second."; then
            cm108_ptt_test
            confirm "Did the radio switch to transmit?" \
                || warn "PTT not confirmed: check the Digirig connection and the PTT line (GPIO ${CM108_GPIO:-3})."
        fi
    else
    PTT_DEVS=(); PTT_LABELS=()
    while IFS=$'\t' read -r dev label near; do
        [ -n "$dev" ] || continue
        PTT_DEVS+=("$dev")
        if [ "$near" = yes ]; then label="$label - next to the sound card"; fi
        PTT_LABELS+=("$label")
    done < <(port_list "$AUDIO_DW")
    if [ -t 0 ] && [ "$ASSUME_YES" != yes ] && [ -z "$DW_PTT_DEV" ]; then
        for i in "${!PTT_DEVS[@]}"; do echo "  $((i + 1))) ${PTT_LABELS[$i]}"; done
        echo "  v) VOX: the radio or interface switches by itself (e.g. SignaLink)"
        PTT_DEFAULT=v; [ ${#PTT_DEVS[@]} -gt 0 ] && PTT_DEFAULT=1
        read -r -p "PTT [$PTT_DEFAULT]: " answer
        answer="${answer:-$PTT_DEFAULT}"
        if [[ "$answer" =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "${#PTT_DEVS[@]}" ]; then
            DW_PTT_DEV="${PTT_DEVS[$((answer - 1))]}"
            case "${PTT_LABELS[$((answer - 1))]}" in *keying*) DW_PTT_LINE=DTR ;; esac
            read -r -p "PTT signal line (RTS/DTR) [$DW_PTT_LINE]: " answer
            DW_PTT_LINE="${answer:-$DW_PTT_LINE}"
        elif [ "${answer,,}" = v ]; then
            PTT_VOX=yes
        else
            DW_PTT_DEV="$answer"
        fi
    elif [ -z "$DW_PTT_DEV" ] && [ ${#PTT_DEVS[@]} -gt 0 ]; then
        DW_PTT_DEV="${PTT_DEVS[0]}"
    fi
    if [ "$PTT_VOX" = yes ]; then
        DIREWOLF_PTT=""
        echo "  VOX: Direwolf sends only audio, no PTT line."
    else
        [ -n "$DW_PTT_DEV" ] && [ -e "$DW_PTT_DEV" ] \
            || die "No serial device for the Direwolf PTT line (or choose VOX)."
        DW_PTT_LINE="$(echo "${DW_PTT_LINE:-RTS}" | tr '[:lower:]' '[:upper:]')"
        [ "$DW_PTT_LINE" = RTS ] || [ "$DW_PTT_LINE" = DTR ] \
            || die "PTT line must be RTS or DTR."
        DIREWOLF_PTT="$DW_PTT_DEV $DW_PTT_LINE"
        if [ -t 0 ] && [ "$ASSUME_YES" != yes ] && [ "$PTT_TEST" = yes ] \
                && confirm "Test PTT now? The radio transmits for 1 second."; then
            (cd "$HERE" && python3 -m gnos_ng.hwdetect key --device "$DW_PTT_DEV" \
                --line "$DW_PTT_LINE") || warn "Could not switch the line."
            confirm "Did the radio switch to transmit?" \
                || warn "PTT not confirmed: check the cable, the radio menu (USB SEND) or choose the other line."
        fi
    fi
    fi
fi

# UKW/UHF: Geraet gleich auf FM-D mit dem breitesten Filter stellen.
# Nur vhf/auto mit eigenem CAT; hf (Mercury/SSB) und both (VHF ohne eigenes
# CAT) bleiben unangetastet.  Fehler sind nie fatal.
if [ "$MESH_ONLY" != yes ] && [ "$RIGCTLD_OK" = yes ] \
        && { [ "$PORTS" = vhf ] || [ "$PORTS" = auto ]; }; then
    run_packet_fm --rig "$RIG_ADDR"
fi

# Kurzwelle: Geraet auf USB-D mit mind. 3 kHz Filter stellen (Betreiber
# 10.12.2026).  Nur wenn das HF-Modem gewaehlt ist (hf/both/auto) und ein
# rigctld laeuft.  Bei reinem HF-Setup (hf) wird kein FM-D gesetzt, auch wenn
# das Geraet auf UKW steht (der CLI-Schalter --hf macht genau das).  Fehler
# sind nie fatal.
if [ "$MESH_ONLY" != yes ] && [ "$RIGCTLD_OK" = yes ] \
        && { [ "$PORTS" = hf ] || [ "$PORTS" = both ] || [ "$PORTS" = auto ]; }; then
    run_packet_fm --hf --rig "$RIG_ADDR"
fi

# Two radios: the VHF radio needs its own CAT/PTT line.  Use a second serial
# device for Direwolf PTT; the HF radio keeps Mercury via rigctld.
if [ "$PORTS" = both ]; then
    say "Second CAT/PTT device for the VHF radio (Direwolf)"
    echo "Available serial devices:"
    ls /dev/serial/by-id/ 2>/dev/null || ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null || true
    if [ -z "$DW_PTT_DEV" ]; then
        for cand in /dev/ttyUSB* /dev/ttyACM* /dev/serial/by-id/*; do
            [ -e "$cand" ] || continue
            [ "$cand" = "$SERIAL" ] && continue
            DW_PTT_DEV="$cand"; break
        done
    fi
    if [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
        read -r -p "VHF CAT/PTT device [$DW_PTT_DEV]: " answer
        DW_PTT_DEV="${answer:-$DW_PTT_DEV}"
        read -r -p "VHF PTT line (RTS/DTR) [$DW_PTT_LINE]: " answer
        DW_PTT_LINE="${answer:-$DW_PTT_LINE}"
    fi
    [ -n "$DW_PTT_DEV" ] && [ -e "$DW_PTT_DEV" ] \
        || die "The 'both' mode needs a second serial device for the VHF radio."
    [ "$DW_PTT_DEV" != "$SERIAL" ] \
        || die "The VHF radio needs its own CAT/PTT device, not the HF device."
    DW_PTT_LINE="$(echo "${DW_PTT_LINE:-RTS}" | tr '[:lower:]' '[:upper:]')"
    [ "$DW_PTT_LINE" = RTS ] || [ "$DW_PTT_LINE" = DTR ] \
        || die "PTT line must be RTS or DTR."
    DIREWOLF_PTT="$DW_PTT_DEV $DW_PTT_LINE"
fi

# ---------------------------------------------------------------- Mercury config
if [ "$PORTS" != vhf ]; then
say "Writing the Mercury configuration"
MCONF_DIR="$HOME/.config/mercury"
mkdir -p "$MCONF_DIR"
MCONF="$MCONF_DIR/mercury-gnos.ini"
cat > "$MCONF" <<EOF
; created by gnos-ng setup.sh
[main]
sound_system = alsa
input_device = $AUDIO
output_device = $AUDIO
capture_channel = left
arq_tcp_base_port = 8300
broadcast_tcp_port = 8100
verbose = true

[ptt]
method = hamlib
hamlib_model = 2
device = $RIG_ADDR
hamlib_serial_speed = $SERIAL_BAUD
hamlib_log_level = 0

[audio]
tx_gain_db = -6.0

[arq]
call_max_s = 300
EOF
echo "  $MCONF"
else
MCONF=""
fi

# ---------------------------------------------------------------- Direwolf config
DWCONF=""
if [ "$PORTS" != hf ]; then
    say "Writing the Direwolf configuration"
    # In a VM the host audio is routed through the hypervisor and is delayed
    # by several hundred ms, while PTT (serial line/CAT) is immediate.  A
    # short TXDELAY then starts the audio before the transmitter is ready and
    # nothing arrives at the receiver; use 60/50 there and 60/10 on real
    # hardware.  Same rule as windows/setup-common.ps1 (Write-DirewolfConf).
    VM_NAME=""
    if command -v systemd-detect-virt >/dev/null 2>&1; then
        VM_NAME="$(systemd-detect-virt 2>/dev/null || true)"
        [ "$VM_NAME" = none ] && VM_NAME=""
    fi
    if [ -z "$VM_NAME" ] && [ -r /sys/class/dmi/id/product_name ]; then
        case "$(cat /sys/class/dmi/id/product_name 2>/dev/null)" in
            *VirtualBox*) VM_NAME=oracle ;;
        esac
    fi
    if [ -n "$VM_NAME" ]; then
        DW_TXDELAY=60
        DW_TXTAIL=50
        DW_TIMING_COMMENT="# VM ($VM_NAME): host audio is delayed, PTT is not - longer lead/tail"
    else
        DW_TXDELAY=60
        DW_TXTAIL=10
        DW_TIMING_COMMENT="# lead time (10 ms units) and release delay"
    fi
    GCONF_DIR="$HOME/.config/gnos-ng"
    mkdir -p "$GCONF_DIR"
    DWCONF="$GCONF_DIR/direwolf.conf"
    cat > "$DWCONF" <<EOF
# created by gnos-ng setup.sh
# Direwolf as the AX.25 modem ($AX25_BAUD Bd, FX.25, KISS/TCP).
ADEVICE $AUDIO_DW
ACHANNELS 1
# Callsign used by Direwolf itself; gnos uses [station] callsign.
MYCALL $CALL
CHANNEL 0
# $AX25_BAUD Bd (1200 = AFSK, 2400 = QPSK); both stations need the same speed
MODEM $AX25_BAUD
# FX.25 forward error correction (plain AX.25 stations still decode it).
# Direwolf 1.6 (Debian 12) ignores this line silently: there the start option
# "-X 16" in the direwolf command of gnos.ini switches FX.25 on.
FX25TX 16
# PTT via rigctld/CAT, a serial line or a CM108 GPIO (Digirig); none = VOX.
$(if [ -n "$DIREWOLF_PTT" ]; then
    case "$DIREWOLF_PTT" in CM108\ *) echo "# GNOS-CM108${CM108_USB:+ usb=$CM108_USB}" ;; esac
    echo "PTT $DIREWOLF_PTT"
else
    echo "# VOX: no PTT line"
fi)
# KISS/TCP port for gnos; no AGWPE server.
KISSPORT 8001
AGWPORT 0
$DW_TIMING_COMMENT
TXDELAY $DW_TXDELAY
TXTAIL $DW_TXTAIL
SLOTTIME 20
PERSIST 35
# wait 450 ms after carrier drops so slow TX->RX stations are ready
DWAIT 45
EOF
    echo "  $DWCONF"
fi

fi

# WirePlumber (PipeWire) no longer uses the radio card; Direwolf and Mercury
# open it directly via ALSA and are not affected.
hide_radio_card() {
    local name dir
    name="$(LC_ALL=C pactl list cards 2>/dev/null | awk -v n="\"$1\"" '
        /^Card #/ {name=""} /Name:/ && name=="" {name=$2}
        /alsa.card = / && $3 == n {print name; exit}')"
    [ -n "$name" ] || { warn "Radio card not found in PipeWire."; return 0; }
    if wireplumber --version 2>/dev/null | grep -q -E '0\.4\.'; then
        dir="$HOME/.config/wireplumber/main.lua.d"
        mkdir -p "$dir"
        cat > "$dir/51-gnos-radio.lua" <<LUA
-- created by gnos-ng setup.sh: the radio's sound card is only for gnos
table.insert(alsa_monitor.rules, {
  matches = { { { "device.name", "equals", "$name" } } },
  apply_properties = { ["device.disabled"] = true },
})
LUA
    else
        dir="$HOME/.config/wireplumber/wireplumber.conf.d"
        mkdir -p "$dir"
        cat > "$dir/90-gnos-radio.conf" <<CONF
# created by gnos-ng setup.sh: the radio's sound card is only for gnos
monitor.alsa.rules = [
  {
    matches = [ { device.name = "$name" } ]
    actions = { update-props = { device.disabled = true } }
  }
]
CONF
    fi
    systemctl --user restart wireplumber >/dev/null 2>&1 || true
    echo "  The desktop no longer uses the radio's sound card (file in $dir)."
}

# Desktop systems often pick the radio's sound card as default output; then
# every system sound would be transmitted.
if [ "$MESH_ONLY" != yes ] && [ -n "$AUDIO" ] && command -v pactl >/dev/null 2>&1; then
    RADIO_CARD="$(sed -n 's/.*CARD=\([^,]*\).*/\1/p' <<<"$AUDIO")"
    RADIO_NUM="$(LC_ALL=C arecord -l 2>/dev/null | sed -n "s/^card \([0-9]*\): $RADIO_CARD \[.*/\1/p" | head -n 1)"
    DEF_SINK="$(LC_ALL=C pactl get-default-sink 2>/dev/null || true)"
    sink_card() {
        LC_ALL=C pactl list sinks 2>/dev/null | awk -v want="$1" '
            /^Sink #/ {name=""} /Name:/ {name=$2}
            /alsa.card = / && name==want {gsub(/"/,"",$3); print $3; exit}'
    }
    if [ -n "$DEF_SINK" ] && [ -n "$RADIO_NUM" ] && [ "$(sink_card "$DEF_SINK")" = "$RADIO_NUM" ]; then
        warn "System sounds of this computer go to the radio's sound card - they would be transmitted."
        OTHER_SINK=""
        for sink in $(LC_ALL=C pactl list short sinks 2>/dev/null | awk '{print $2}'); do
            [ "$(sink_card "$sink")" != "$RADIO_NUM" ] && OTHER_SINK="$sink" && break
        done
        if [ -n "$OTHER_SINK" ] && confirm "Send system sounds to another output instead?"; then
            pactl set-default-sink "$OTHER_SINK" && echo "  System sounds now go to $OTHER_SINK."
        elif confirm "Keep the desktop (system sounds, browser) away from the radio's sound card?"; then
            hide_radio_card "$RADIO_NUM"
        else
            echo "  Please switch off system sounds on this computer." >&2
        fi
    fi
fi

# ---------------------------------------------------------------- web interface
# Bedienung im Browser.  Ein schon gesetztes Passwort (nur der Hash) und der
# Port bleiben beim erneuten Setup erhalten.
say "Web interface"
WEB_FRESH_INSTALL=no
if [ "${UPGRADE_MODE:-ask}" = no ] \
    || [ ! -f "${HERE:-}/start.sh" ] \
    || [ ! -f "${GNOS_SETUP_EXISTING_INI:-$HOME/.config/gnos-ng/gnos.ini}" ]; then
    WEB_FRESH_INSTALL=yes
fi
WEB_HASH="$(ini_value web password_hash || true)"
WEB_PW_CHANGE_REQ="$(ini_value web password_change_required || true)"
if [ -n "$WEB_HASH" ]; then
    WEB_PW_CHANGE_REQ=no
elif [ "$WEB_FRESH_INSTALL" = yes ]; then
    WEB_PW_CHANGE_REQ=yes
elif [ "${WEB_PW_CHANGE_REQ,,}" = yes ]; then
    WEB_PW_CHANGE_REQ=yes
else
    WEB_PW_CHANGE_REQ=no
fi
WEB_PORT="$(ini_value web port || true)"
case "$WEB_PORT" in ''|*[!0-9]*) WEB_PORT=8780 ;; esac
if [ "$WEB" = ask ]; then
    OLD_EN="$(ini_value web enabled || true)"
    OLD_HOST="$(ini_value web host || true)"
    # Vorgabe (Betreiber 04.12.2026): im Heimnetz erreichbar; eine
    # bisherige Wahl in der gnos.ini bleibt
    case "${OLD_EN,,}" in
        yes|on|1|true) WEB=local; [ "$OLD_HOST" = 0.0.0.0 ] && WEB=lan ;;
        '') WEB=lan ;;
        *) WEB=no ;;
    esac
    if [ -t 0 ] && [ "$ASSUME_YES" != yes ]; then
        echo "  gnos is used in a web browser (PC, tablet, phone)."
        echo "  1 = only on this computer (https://127.0.0.1:$WEB_PORT)"
        echo "  2 = also in the home network (LAN); from outside only via VPN"
        case "$WEB" in local) def=1 ;; *) def=2 ;; esac
        read -r -p "Web interface [$def]: " answer
        case "${answer:-$def}" in
            1) WEB=local ;;
            *) WEB=lan ;;
        esac
    fi
fi
case "$WEB" in
    local) WEB_ENABLED=yes; WEB_HOST=127.0.0.1 ;;
    lan) WEB_ENABLED=yes; WEB_HOST=0.0.0.0 ;;
    *) WEB_ENABLED=no; WEB_HOST=127.0.0.1 ;;
esac
echo "  Web interface: $WEB (port $WEB_PORT)"
dbg "web=$WEB port=$WEB_PORT hash=$([ -n "$WEB_HASH" ] && echo set || echo empty)"

# ---------------------------------------------------------------- gnos config
say "Writing the gnos-ng configuration"
GCONF_DIR="$HOME/.config/gnos-ng"
DATA_DIR="$HOME/.local/share/gnos-ng"
LOG_DIR="$HOME/.local/state/gnos-ng"
mkdir -p "$GCONF_DIR" "$DATA_DIR/received" "$LOG_DIR"
GCONF="$GCONF_DIR/gnos.ini"

# ---------------------------------------------------------------- radio port sections
# Only the selected variant is active; the commented example above stays in
# every file.  hf activates nothing and keeps the old compatibility mode.
PORTS_ACTIVE=""
PORTS_DEFAULT="hf"
PORT_SECTIONS=""
SHUTDOWN_PROC=yes
SHUTDOWN_MATCH=mercury-gnos.ini
if [ "$MESH_ONLY" != yes ]; then
    # VHF port: with CAT gnos sets the radio to FM-D/FM when it starts
    VHF_RIG=""
    [ "$RIGCTLD_OK" = yes ] && VHF_RIG="$RIG_ADDR"
    case "$PORTS" in
        vhf)
            PORTS_ACTIVE="vhf"
            PORTS_DEFAULT="vhf"
            SHUTDOWN_PROC=no
            SHUTDOWN_MATCH=""
            PORT_SECTIONS="$(cat <<EOF
[port:vhf]
; Direwolf/AX.25 for VHF/UHF (1200 Bd)
modem = direwolf
; modem host (loopback for a local Direwolf)
host = 127.0.0.1
; Direwolf KISS-TCP port (0 = Direwolf default 8001)
kiss_port = 8001
; start Direwolf together with gnos
autostart = yes
; Direwolf start command (-t 0 = no text colours)
command = direwolf -c "$DWCONF" -t 0 -X 16
; at start set the radio to FM-D/FM on VHF/UHF (CAT via rigctld, empty = off)
rig = $VHF_RIG
; 1200 Bd: wait 8000 ms for an acknowledgement
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
; channel bit rate for the transmit-time estimate
baud = $AX25_BAUD
; lead time per transmission in ms (TXDELAY + modem latency)
tx_overhead_ms = 1000
EOF
)"
            ;;
        both)
            PORTS_ACTIVE="hf, vhf"
            PORTS_DEFAULT="hf"
            PORT_SECTIONS="$(cat <<EOF
[port:hf]
; HF via Mercury from [mercury], same as before
modem = mercury
host = 127.0.0.1
port = 8300
broadcast_port = 8100
autostart = no
command =

[port:vhf]
; Direwolf/AX.25 for VHF/UHF on the second radio (1200 Bd)
modem = direwolf
host = 127.0.0.1
kiss_port = 8001
autostart = yes
command = direwolf -c "$DWCONF" -t 0 -X 16
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
baud = $AX25_BAUD
tx_overhead_ms = 1000
EOF
)"
            ;;
        auto)
            PORTS_ACTIVE="trx"
            PORTS_DEFAULT="trx"
            PORT_SECTIONS="$(cat <<EOF
[port:trx]
; one radio for HF and VHF: CAT chooses the modem
modem = auto
host = 127.0.0.1
port = 8300
broadcast_port = 8100
kiss_port = 8001
; start the selected modem together with gnos
autostart = yes
; rigctld address for frequency and mode (required)
rig = $RIG_ADDR
cat_poll = 5
cat_settle = 10
; modem start commands for auto (command does not apply)
mercury_command = mercury -C "$MCONF"
direwolf_command = direwolf -c "$DWCONF" -t 0 -X 16
; 1200 Bd: wait 8000 ms for an acknowledgement
t1_ms = 8000
; keepalive: poll a silent connection after 180 s (finds dead links)
t3_ms = 180000
t2_ms = 1500
; polls without an answer before the link is given up (about 45 s)
retry = 5
baud = $AX25_BAUD
tx_overhead_ms = 1000
EOF
)"
            ;;
    esac
fi
if [ "$HAMNET" = yes ]; then
    # HAMNET port: AX.25 over KISS/TCP to the central station (no modem)
    # radio "hf" without [ports] active (old mode) must stay: then list it
    if [ -n "$PORTS_ACTIVE" ]; then PORTS_ACTIVE="$PORTS_ACTIVE, hamnet"
    elif [ "$MESH_ONLY" != yes ]; then PORTS_ACTIVE="hf, hamnet"
    else PORTS_ACTIVE="hamnet"; fi
    [ "$HAMNET_ONLY" = yes ] && PORTS_DEFAULT="hamnet"
    PORT_SECTIONS="$PORT_SECTIONS

[port:hamnet]
; HAMNET: AX.25 over TCP to the central station, as if by radio
modem = hamnet
host = $HAMNET_HOST
kiss_port = $HAMNET_PORT"
    [ -n "$HAMNET_KEY" ] && PORT_SECTIONS="$PORT_SECTIONS
secret = $HAMNET_KEY"
    PORT_SECTIONS="$PORT_SECTIONS
beacon_enabled = no
"
fi
# --- end radio port sections ---

cat > "$GCONF" <<EOF
; created by gnos-ng setup.sh
[station]
callsign = $BASE_CALL
ssid = $SSID
; mail by radio always uses <callsign>-7 (SSID 7 is reserved)
hostname = $HOSTNAME_DEFAULT
sysopname = $BASE_CALL
motd = $CALL gnos-ng
; disconnect a radio chat after this many seconds without data (0 = never)
chat_timeout = 3600

[mercury]
host = 127.0.0.1
port = 8300
; vara-arq = Mercury/radio, none = MeshCom only
transport = $TRANSPORT
vara_bandwidth = 2300
reconnect_delay = 5
; collect short send pieces for n ms and send them together
coalesce_ms = 200
; KISS/TCP broadcast port (Mercury broadcast_tcp_port)
broadcast_port = 8100
shutdown_process = $SHUTDOWN_PROC
shutdown_match = $SHUTDOWN_MATCH
; start Mercury automatically with the command below (yes/no)
autostart = no
; command line to start Mercury; empty = start it yourself
command =

[ports]
; comma-separated active radio ports; empty = one port "hf" from [mercury]/[ax25]
active = $PORTS_ACTIVE
; port for connections without a port name (empty = first port)
default = $PORTS_DEFAULT
; Example (nothing is activated, active stays empty): a second port "vhf"
; with Direwolf as the modem; every key is shown with its default value.
; [port:vhf]
; modem of this port: mercury | direwolf | ax25 | none | auto (CAT)
; modem = direwolf
; modem host (loopback for a local Direwolf)
; host = 127.0.0.1
; Mercury/VARA ARQ base port (not used by Direwolf)
; port = 8100
; KISS broadcast port for Mercury beacons (0 = port - 200)
; broadcast_port = 0
; Direwolf KISS-TCP port (0 = Direwolf default 8001)
; kiss_port = 0
; start the modem automatically (yes/no)
; autostart = no
; modem start command, e.g. direwolf -c direwolf.conf -t 0
; command =
; rigctld address for CAT (empty = no CAT); modem = auto needs it
; rig =
; Icom CI-V or Yaesu CAT without rigctld, e.g. COM1:19200:A2 or COM5:38400:yaesu (empty = none)
; civ =
; at start: VHF/UHF -> FM-D/FM (never during operation)
; cat_set_mode = yes
; CAT poll interval in s (fractions allowed, e.g. 0.05)
; cat_poll = 5
; new frequency/mode must stay stable this many s before switching
; cat_settle = 10
; Mercury start command for modem = auto (command does not apply there)
; mercury_command =
; Direwolf start command for modem = auto (command does not apply there)
; direwolf_command =
; AX.25 packet length, window, retries and timers for this port
; paclen = 200
; maxframe = 4
; retry = 8
; 1200 Bd: 8000, 9600 Bd: 4000
; t1_ms = 8000
; t3_ms = 180000
; t2_ms = 1500
; simultaneous AX.25 connections on this port (1-8; Mercury: always 1)
; max_links = 3
; channel bit rate for the transmit-time estimate (0 = unknown, no extra time)
; baud = 0
; lead time per transmission in ms, e.g. TXDELAY + modem latency
; tx_overhead_ms = 0
; DCD: wait this many s for a free channel before calling or beaconing (0 = no wait)
; dcd_max_wait = 30
; optional KISS parameters for Direwolf (empty = keep direwolf.conf, send nothing)
; TXDELAY in ms (command 0x01, sent in 10-ms units)
; kiss_txdelay =
; PERSIST 0-255 (command 0x02)
; kiss_persist =
; SLOTTIME in ms (command 0x03, sent in 10-ms units)
; kiss_slottime =
; beacon for this port (empty = the [beacon] values above)
; beacon_enabled = no
; beacon_interval = 900
; beacon_text =
; HAMNET (modem = hamnet: host = server, kiss_port = 8093; modem = hamnet-server:
; central station, host = 0.0.0.0) - allowed callsigns, any SSID (empty = nobody)
; allow =
; modem = hamnet-server: keys per callsign "CALL:key, CALL:key" (python3 -m gnos_ng.hamnet newkey)
; secrets =
; modem = hamnet-server: require_key = no (default; open for every valid callsign, valid keys still accepted)
; or require_key = yes for the old allow/key requirement
; require_key = no
; modem = hamnet: own key from the sysop of the central station
; secret =

$PORT_SECTIONS
[ukw]
; fair scheduling for concurrent UKW links; only active on an authorized CSL
dynamic = no

[routes]
; static route: CALL = port name (a key without SSID matches all SSIDs)
; DB0XYZ = vhf

[ax25]
; relay 1:1 connections via this station (c CALL via YOURCALL); broadcasts are not repeated
digipeat = yes
paclen = 200
maxframe = 4
retry = 20
t1_ms = 15000
t3_ms = 0
t2_ms = 1500
maxheard = 20
; remove stations not heard for n days from MHeard (0 = never)
mheard_keep_days = 7
beacon_interval = 0
beacon_text = $CALL gnos-ng QRV
accept_incoming = yes
; simultaneous AX.25 connections per port (1-8; Mercury ignores this)
max_links = 3
; accept the base callsign (SSID 0) as 1:1 chat address even if the station uses an own SSID
chat_base_alias = yes

[beacon]
enabled = $BEACON_ON
interval = 900
text = $CALL gnos-ng QRV - mail possible
; time broadcast with the local time every 6 hours (0, 6, 12, 18) (yes/no;
; the CSL enables this later); radio/HAMNET only, never Mercury
time_broadcast = no
; every 4 hours (0/4/8/12/16/20, 2 min after the time broadcast) a fun line
; about gnos-ng as a broadcast (yes/no)
fun_broadcast = no

[convers]
; HF conversations need consent from both sides (yes/no)
require_consent = yes
; seconds to wait for an INVITE answer
invite_timeout = 120
; accept every INVITE without asking (yes/no)
auto_accept = no
; allow the local telnet gateway to invite HF stations
telnet_can_invite = yes
; cross-convers: bytes of backlog on a participant's link before forwarded
; lines are dropped for it (0 = off); then one "text shortened" notice
max_backlog = 1024
; convers room under its own callsign (radio): whoever connects is in the
; channel at once; callsign empty = base callsign with -11
room_enabled = no
room_callsign =
room_channel = #gnos
room_max_sessions = 5
; disconnect after n minutes without own input (0 = never)
room_timeout_min = 60
; history in KB kept across restarts; lines per /up page; file (empty = next to gnos.ini)
room_history_kb = 50
room_page_lines = 15
room_history =
; Ping-Pong convers server (conversd, e.g. in HAMNET), empty = off; room members switch with /join <number>;
; pingpong_backup = backup node (host:port, empty = none)
; pingpong_channel = channel linked with the room channel (empty = none, e.g. 262)
; pingpong_topic = channel topic set on connect (empty = none)
pingpong_host =
pingpong_port = 3600
pingpong_backup =
pingpong_channel =
pingpong_topic =

[ip]
address = 44.130.17.200
netmask = 255.255.255.0
ttl = 16

[smtp]
gateway = $SMTP_GATEWAY
# Mailforwarder (BBS): set (e.g. DB0SEP-2) -> ALL mail goes to this mail
# server, which delivers it. Empty = deliver yourself.
mailforwarder = $MAILFWD
# HF callsign of the BBS (mailforwarder); empty = same as mailforwarder
mailforwarder_hf = $MAILFWD_HF
# MeshCom node through which the BBS is reached in the mesh (e.g. DB0SEP-12)
mailforwarder_node = $MAILFWD_NODE
# station with the internet mail gateway (mi); internet mail goes there
internet_gateway = DL4QB-2
timer = 3600
send_timeout = 180
connect_timeout = 300
retry_interval = 300
; random delay (s) before mail calls to avoid collisions
connect_jitter = 30
; accept and forward mail for other callsigns (mail server)
relay = yes
; shorter call time (s) when MeshCom or relay is available
fallback_timeout = 90
; drop relayed mail after this many hours (0 = never)
relay_max_age = 72
; largest accepted mail in bytes
max_mail_size = 65536
require_mheard = yes
mheard_max_age = 960
; no radio answer and not heard for this long: only then ask via MeshCom
mesh_poll_after = 1800

[bbs]
; own mailbox with its own callsign, radio only (VHF/HF); no access from
; MeshCom, convers or telnet.  Sysop at the keyboard: ':c bbs'
enabled = no
; empty = your base callsign with -10
callsign =
max_sessions = 5
timeout_min = 10
user_create_bulletin = yes
max_bulletins = 50
max_text_kb_vhf = 16
max_text_kb_hf = 4
max_attach_kb_vhf = 256
max_attach_kb_hf = 32
; upload limit for 7PLUS (7+) attachments in KB
sevenplus_max_kb = 500
; keep mailbox messages this many days, older ones are deleted (0 = keep forever)
keep_days = 90
; relative = next to gnos.ini
data_dir = bbs
; OpenBCM-compatible telnet port for users and store-and-forward (4719, 0 = off)
telnet_port = 0
; listening address for BBS telnet (0.0.0.0 = all interfaces incl. HAMNET)
telnet_host = 0.0.0.0
; hierarchical address for R: lines in store-and-forward (e.g. DL4QB.#NW.DEU.EU)
haddress =
; callsign for BBS telnet / HAMNET S&F (empty = callsign; never used on VHF/UHF)
telnet_callsign =

[bbs_sync]
; virtual Mailbox window for local posts and rubric sync (bbs_sync.ini)
local_window = yes
; target BBS callsign for automatic radio sync (e.g. DL4QB-10, empty = off)
target = ${BBS_SYNC_TARGET:-DL4QB-10}
; daily start time HH:MM (e.g. 23:00, 00:00 = every 2 hours at a random minute, empty = manual via :mb now)
time = 00:00
; max attachment size in KB for local upload and sync
max_attach_kb = 30
; max age in days for initial sync of subscribed rubrics (0 = all)
max_age_days = 14

[files]
receive_dir = $DATA_DIR/received
max_size = 1048576
chunk_size = 200
buffer_threshold = 800
auto_accept = yes
; seconds to wait for the file header / first acknowledgement
start_timeout = 120
; seconds without progress before a transfer is aborted
receive_timeout = 120
timeout = 180

[telnet]
enabled = yes
host = 127.0.0.1
port = 2323
default_channel = #gnos
motd = $CALL gnos-ng Convers-Gateway
; shared telnet password (empty = the password is the callsign)
password =

[web]
; web interface in the browser
enabled = $WEB_ENABLED
; 0.0.0.0 = LAN (default); 127.0.0.1 = only this computer
host = $WEB_HOST
; TCP port (not 8300/8301/8100/8001/2323/1799)
port = $WEB_PORT
; empty = default password admin; LAN access always uses HTTPS
password_hash = $WEB_HASH
; force password change on first web access for fresh installations (yes/no)
password_change_required = $WEB_PW_CHANGE_REQ
; minutes without activity until a new login is needed
session_minutes = 120
; HTTPS with self-signed certificate (yes/no)
https = yes
; both set = your own certificate (takes precedence over self-signed)
cert_file =
key_file =
; open the browser when gnos starts (only for a local address)
open_browser = $WEB_ENABLED
; colour scheme default: auto (follows the system), light, dark
theme = auto
; show Store & Forward admin page in web interface (yes/no, default no)
bbs_admin = no

[ui]
; screen: advanced = all windows (the setup always writes this);
; meshcom = reduced screen (2 mesh chats + mail)
profile = $UI_PROFILE
monitor_height = 10
monitor = $MONITOR
fake_traffic = no
fake_interval = 7
fake_calls = DL4QB,DG6DBN,DL4DI,DH4DAN
color = yes
history_size = 200
; show the "Mail Monitor" window (delivery, pickup); no = see the monitor
mail_monitor = no
; show the "Mail Review" window with recent mails (yes/no)
mail_review = no
chat_spacing = yes
; clear the workspace of the active window before a command (yes/no);
; an open HF chat, an open mesh chat and the BBS/mail dialog keep their text
clear_on_command = yes
; notify tones on chat connect and new mail (yes/no, ':notify on|off|test');
; notify_sound: auto = a sound card that is not the radio (via SSH or
; without such a card: terminal bell), bell, or a device name
notify = yes
notify_sound = auto
; more name parts of radio sound cards that never get a tone (comma list)
notify_exclude =

[meshcom]
; MeshCom via EXTUDP (UDP 1799). node_ip and node_call are YOUR own
; MeshCom node; its EXTUDP must point to this computer (a node delivers to
; one IP only).
enabled = $MESH_EN
; callsign in the mesh; empty = [station] callsign
mesh_call =
; words that trigger the old BBS answers (empty = off)
legacy_bbs =
; answer text for legacy BBS words (empty = built-in)
legacy_text =
; help text for legacy BBS words (empty = built-in)
legacy_help =
node_ip = $MESH_NODE_IP
node_call = $MESH_NODE_CALL
port = $MESH_NODE_PORT
; local address for the EXTUDP socket
bind = 0.0.0.0
accept_ips = $MESH_NODE_IP
; log messages from these IPs without using them (analysis only)
monitor_ips =
; DM prefix that opens the channel
prefix = hf:
max_chats = 4
timeout = 300
; close an open mesh channel after n s without traffic (0 = never)
client_timeout = 0
; warn when opening a channel not heard for n s (0 = off)
open_warn_age = 3600
; seconds between outgoing lines in the mesh
tx_delay = 10
; seconds to wait for a delivery acknowledgement
ack_timeout = 120
; automatic retries (0 = never)
retries = 0
max_bytes = 110
reply_prefix = yes
; prefix for test phases (empty = off)
test_prefix =
; message when all mesh chats are busy
busy_text = all chats busy, please try later
open_text = Hf channel open
close_text = Hf channel timeout
; DM without tag (e.g. from the phone app): ask before accepting the chat
; (yes | no). no = keep the old short hold without asking.
dm_ask = yes
; how long (s) to hold DMs of a sender while the question is open
dm_ask_hold = 600
; after "no" do not ask the same sender again for this many seconds
dm_ask_block = 1800
; allow convers (chat rooms) via MeshCom (yes/no)
convers = yes
; allow mail delivery via MeshCom (yes/no)
mail_via_mesh = yes
; seconds a station counts as heard in the mesh stream
mail_heard_window = 600
; maximum lines for mail delivered as mesh DMs
mail_max_lines = 6
; seconds to wait for the delivery acknowledgement
mail_ack_wait = 900
; keep the raw mesh stream for n s
stream_keep = 1800
; hide matching lines from Mesh Live (window 5), comma-separated globs
stream_ignore = test*, tst*, wetter*, wx*, *temp=*, *hum=*, *luftdruck*, meshcomwebdesk*
; prefix for own lines in Mesh Live (e.g. DL4QB-2, empty = none)
live_prefix =
; raw stream file (empty = next to the mailbox)
stream_file =
mail_any_ssid = yes
mail_pickup = yes
pickup_notice_interval = 43200
pickup_hold = 168
; retries per pickup notice without acknowledgement
pickup_notice_retries = 1
; seconds before repeating an unacknowledged pickup notice
pickup_notice_retry_delay = 1800
; ignore duplicate mail within n s (0 = off)
mail_dup_window = 7200
; poll a remote gnos station for mail every n s (0 = off)
pickup_poll_interval = 7200
; with a radio port: ask via MeshCom at most every n s
pickup_mesh_interval = 21600
; first poll after n s
pickup_poll_delay = 120
; random extra delay for the first poll
pickup_poll_jitter = 90
; restart a silent pickup after n s (0 = off)
pickup_restart = 300
; lines per pickup step with m?
pickup_lines = 2
; at most this many lines per mail with m?, then 'mail too long for MeshCom' (0 = all)
pickup_max_lines = 6
; m? requests without mail before the lock hint
pickup_nomail_max = 3
; seconds of the no-mail lock per base callsign
pickup_nomail_lock = 900
; MeshCom mail submissions (m:, mi:, gm:) per base callsign before refusal
mail_submit_max = 3
; seconds of the MeshCom submission window (HAMNET/UKW are not limited)
mail_submit_window = 900
page_lines = 3
forward_timeout = 900
presence = yes
presence_urls = https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json
presence_interval = 1800
presence_max_age = 3600
; seconds for one server-list request
presence_timeout = 20

[mesh_route]
; mesh routing (RIP/DSR hybrid over VHF), see docs/mesh-routing-plan.md
enabled = yes
; seconds between two HELLO frames per port, +/- jitter
hello_interval = 200
hello_jitter = 30
; adaptive HELLO: slower when the neighbourhood is quiet (max. seconds per medium)
hello_adaptive = yes
hello_max_ukw = 900
hello_max_hamnet = 1200
; VHF neighbours from which the minimum interval grows (0 = off)
hello_density = 10
; extra HELLO for a new neighbour
fast_hello = yes
; switch to another route at once when the first hop fails
fast_failover = yes
; seconds until a silent neighbour is dropped
neighbor_valid = 700
max_hops = 16
; seconds a route stays valid
route_ttl = 700
; routes kept per destination
max_alternatives = 3
; ukw | ukw,hamnet
media = ukw
; also use HAMNET ports (HELLO and route search over HAMNET, gateways between HAMNET and VHF)
hamnet = yes
; expanding ring search: hop limits per step
ring = 1,3,6,12,16
; seconds to wait per step (plus rreq_wait_hop * 2 * hops)
rreq_wait_base = 4
rreq_wait_hop = 1.5
; random delay before forwarding or answering a route request
rreq_jitter_min = 0.5
rreq_jitter_max = 3
; own route requests per minute
search_rate = 6
; forwarded route requests per minute
forward_rate = 30
; seconds before a failed search is repeated, doubled per failure
backoff_min = 60
backoff_max = 900
; stations may answer from their route cache (yes/no)
cache_reply = yes
; seconds a failed link stays blocked
block_seconds = 300
; route mail through the mesh (needs enabled = yes; old stations keep working)
mail_routing = yes
; search the mesh for a mail target only if it is known as a GNOS mesh station
; (known = only known stations; all = search for every waiting mail, for tests)
mail_search = known
; longest mail path (stations); at least 5
mail_max_hops = 8
; seconds until a missing delivery receipt is reported
ack_timeout = 21600
; seconds without receipt before the mail is sent again via another first hop
resend_after = 1800
; how often at most
max_resends = 2
; 1:1 chat: set the digipeater path automatically from the mesh route and try
; other routes on timeout (yes/no; default on)
chat_routing = yes
; route each HAMNET port separately as HAMNET:<PORT>; ONLY needed for a
; cascade (several HAMNET ports on one node, e.g. client to a central station
; plus own HAMNET server) - NOT needed with one HAMNET port (star), leave off
hamnet_port_split = no
; 1:1 text chat over node chains (FlexNet-style; default on; fallback to via remains
; for old stations or if relay is not available)
chat_relay = yes

[images]
enabled = yes
retention_days = 7
max_bytes = 6144
ukw_offline_limit = 8
poll_minutes = 30
poll_jitter_minutes = 10
sync_target =
max_body_bytes = 32768
max_thumb_bytes = 4096

[paths]
mailbox = $DATA_DIR/mailbox.db
; internal backup at start and daily (empty = folder 'backup' next to the mailbox), states kept (0 = off)
backup_dir =
backup_keep = 0
; folder for manual user backups (.gnosbackup); empty = visible default (~/GNOS-Backups)
backup_export_dir =
mheard = $DATA_DIR/mheard.json
log = $LOG_DIR/gnos.log
; rotate the log after this many bytes
log_max_bytes = 1000000
; number of rotated log files to keep
log_backups = 5

[aprs]
; optional APRS add-on (off by default; enable manually in the web settings)
enabled = no
; APRS callsign and APRS-IS passcode are entered by each user in the web settings
; (empty by default; no prefill)
callsign =
passcode =
; home coordinates for map centre and optional radius filter
home_lat =
home_lon =
; map: osm = OpenStreetMap tiles (browser needs internet), none = no tiles
map_tiles = osm
; local LoRa iGate via KISS/TCP (receive only; no LoRa transmit)
kiss_enabled = no
kiss_host =
kiss_port = 8001
; APRS-IS (port 14580, user-defined filter); manual TX only with is_tx_enabled = yes
is_enabled = no
is_host = euro.aprs2.net
is_port = 14580
is_filter =
is_tx_enabled = no
packet_retention_days = 7
station_retention_days = 30

[update]
; check the internet (GitHub, HiDrive) for new gnos-ng versions and offer them in the web interface
enabled = yes
; hours between checks (1-168)
check_hours = 6
; update source: auto = GitHub primary, HiDrive only as fallback (a root other than / = HiDrive only),
; github = GitHub only, hidrive = HiDrive only
source = auto
; GitHub repository (owner/name) with the signed release packages
github_repo = DL4QB/gnos-ng
; HiDrive share id of the release folder (fallback source)
share = 2nyxm4gfpg
; folder inside the share (/ = normal releases)
root = /
; older program folders kept after a successful update (1-5)
keep_versions = 2
EOF
chmod 600 "$GCONF"
echo "  $GCONF"

# Web-Passwort: nur abfragen, wenn noch keins gesetzt ist
if [ "$WEB_ENABLED" = yes ]; then
    WEB_CERT_TRUSTED=no
    if install_web_cert "$GCONF_DIR"; then
        WEB_CERT_TRUSTED=yes
    fi
    if [ -z "$WEB_HASH" ]; then
        if [ "$WEB_PW_CHANGE_REQ" = yes ]; then
            echo "  Web password: default 'admin' - you must change it on first web login"
        else
            echo "  Web password: default 'admin' - please change it in the browser (Settings)"
        fi
        echo "  or: cd $HERE && python3 -m gnos_ng --config $GCONF --web-passwd"
    else
        echo "  Web password: kept from the previous configuration"
    fi
    if [ "$WEB_HOST" = 0.0.0.0 ]; then
        LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
        echo "  Web interface in the LAN: https://${LAN_IP:-<this computer>}:$WEB_PORT/"
        echo "  Access from outside only via VPN - no port forwarding in the router."
        allow_web_firewall_port "$WEB_PORT"
    else
        echo "  Web interface: https://127.0.0.1:$WEB_PORT/"
    fi
    if [ "$WEB_CERT_TRUSTED" = yes ]; then
        echo "  HTTPS certificate trusted for Chrome/Chromium/Firefox."
    else
        echo "  Note: the browser will show a certificate warning on first visit (confirm once)."
    fi
    echo "  Enable systemd service anytime with: ./gnos-service.sh enable (view: tmux attach -t gnos)"
fi
BBS_TELNET_PORT="$(ini_value "$GCONF" bbs telnet_port 2>/dev/null || true)"
if [ -n "$BBS_TELNET_PORT" ] && [ "$BBS_TELNET_PORT" -gt 0 ] 2>/dev/null; then
    echo "  BBS telnet (OpenBCM-compatible): TCP port $BBS_TELNET_PORT (manage users with :bbsuser)"
    if command -v ufw >/dev/null 2>&1 && $SUDO -n ufw status 2>/dev/null | grep -q "Status: active"; then
        $SUDO ufw allow "$BBS_TELNET_PORT/tcp" comment "gnos-ng BBS TCP $BBS_TELNET_PORT" >>"$SETUP_LOG" 2>&1 \
            && echo "  Firewall (ufw): TCP $BBS_TELNET_PORT allowed" \
            || warn "ufw: could not allow TCP $BBS_TELNET_PORT"
    fi
fi

# ---------------------------------------------------------------- start script
say "Creating the start script"
NEED_MERCURY=yes
if [ "$PORTS" = vhf ] || [ "$PORTS" = auto ]; then
    # vhf: no Mercury at all; auto: gnos starts the right modem itself.
    NEED_MERCURY=no
fi
if [ "$MESH_ONLY" = yes ]; then
cat > "$HERE/start.sh" <<EOF
#!/usr/bin/env bash
# created by setup.sh (MeshCom only, no Mercury)
set -u
# gnos-service-arg-handled
if [ "\${GNOS_SERVICE:-0}" != "1" ]; then
    for _gnos_arg in "\$@"; do
        if [ "\$_gnos_arg" = "--service" ]; then
            _GNOS_SH_DIR="\$(cd "\$(dirname "\${BASH_SOURCE[0]}")" && pwd -L)"
            exec "\$_GNOS_SH_DIR/gnos-service.sh" start
        fi
    done
fi
cd "$HERE"
python3 -m gnos_ng --config "$GCONF" "\$@"
EOF
else
cat > "$HERE/start.sh" <<EOF
#!/usr/bin/env bash
# created by setup.sh
set -u
# gnos-service-arg-handled
if [ "\${GNOS_SERVICE:-0}" != "1" ]; then
    for _gnos_arg in "\$@"; do
        if [ "\$_gnos_arg" = "--service" ]; then
            _GNOS_SH_DIR="\$(cd "\$(dirname "\${BASH_SOURCE[0]}")" && pwd -L)"
            exec "\$_GNOS_SH_DIR/gnos-service.sh" start
        fi
    done
fi
HERE="$HERE"
MCONF="$MCONF"
GCONF="$GCONF"
LOGDIR="$LOG_DIR"
NEED_MERCURY="$NEED_MERCURY"
mkdir -p "\$LOGDIR"
# Startparameter gehen an gnos (z. B. ./start.sh --modem ax25).
# --modem ax25 / --no-mercury: Mercury nicht starten.  (--modem mercury
# braucht nichts: bei hf/both startet das Skript Mercury ohnehin, bei auto
# startet gnos das Modem selbst.)
case " \$* " in
    *" --modem ax25 "*|*" --modem=ax25 "*|*" --modem direwolf "*|*" --modem=direwolf "*|*" --no-mercury "*|*" --nomercury "*)
        NEED_MERCURY=no ;;
esac

if [ "\$NEED_MERCURY" = yes ]; then
if ! ss -ltn 2>/dev/null | grep -q ':8300 '; then
    echo "Starting Mercury ..."
    nohup mercury -C "\$MCONF" >"\$LOGDIR/mercury.log" 2>&1 &
    MPID=\$!
    for _ in \$(seq 1 30); do
        sleep 0.5
        ss -ltn 2>/dev/null | grep -q ':8300 ' && break
    done
    if ! kill -0 "\$MPID" 2>/dev/null; then
        echo "Mercury could not start. Log:" >&2
        tail -20 "\$LOGDIR/mercury.log" >&2
        exit 1
    fi
else
    MPID=""
fi
else
    MPID=""
fi

cleanup() {
    if [ -n "\${MPID:-}" ]; then
        kill "\$MPID" 2>/dev/null
    fi
    if [ "\$NEED_MERCURY" = yes ] && [ -n "\$MCONF" ]; then
        for pid in \$(pgrep -x mercury 2>/dev/null); do
            if tr '\\0' ' ' < "/proc/\$pid/cmdline" 2>/dev/null | grep -Fq -- "\$MCONF"; then
                kill "\$pid" 2>/dev/null
            fi
        done
    fi
}
trap cleanup EXIT

$(if [ "$SHARED_RIG" != yes ]; then cat <<'RIGEOF'
if ! systemctl is-active --quiet rigctld-gnos.service; then
    if [ "${GNOS_SERVICE:-0}" = "1" ]; then
        sudo -n systemctl start rigctld-gnos.service >/dev/null 2>&1 || true
    else
        sudo systemctl start rigctld-gnos.service 2>/dev/null || true
    fi
fi
RIGEOF
fi)
cd "\$HERE"
# gnos laeuft als Kindprozess, Signale werden weitergereicht: ein von der
# Shell abgefangenes SIGHUP (Terminal/tmux geschlossen) kam sonst nie bei
# gnos an - gnos lief ohne Terminal weiter und belegte einen CPU-Kern.
# 0<&0 behaelt die Tastatur (ohne Jobsteuerung sonst /dev/null).
trap ':' INT
python3 -m gnos_ng --config "\$GCONF" "\$@" 0<&0 &
GPID=\$!
trap 'kill -TERM "\$GPID" 2>/dev/null' HUP TERM
RC=0
while kill -0 "\$GPID" 2>/dev/null; do
    wait "\$GPID"
    RC=\$?
done
exit "\$RC"
EOF
fi
chmod +x "$HERE/start.sh"
chmod +x "$HERE/gnos-service.sh" 2>/dev/null || true

# ---------------------------------------------------------------- desktop icon
# like the Windows setup: one icon "gnos-ng" on the desktop and in the menu
say "Creating the desktop icon"
if [ "$WEB" = no ]; then
    PYTHONPATH="$HERE" python3 -m gnos_ng.background write-desktop "$HERE" --terminal
else
    PYTHONPATH="$HERE" python3 -m gnos_ng.background write-desktop "$HERE"
fi
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
echo "  Menu entry: $APP_DIR/gnos-ng.desktop"
DESKTOP_DIR="$(command -v xdg-user-dir >/dev/null 2>&1 && xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESKTOP_DIR" ] && [ "$DESKTOP_DIR" != "$HOME" ] || DESKTOP_DIR="$HOME/Desktop"
if [ -f "$DESKTOP_DIR/gnos-ng.desktop" ]; then
    echo "  Desktop icon: $DESKTOP_DIR/gnos-ng.desktop"
fi

# ---------------------------------------------------------------- PTT test
# Cleanup is armed BEFORE keying: on an error or abort (Ctrl+C, set -e) PTT
# is released.
PTT_ARMED=no
ptt_off() {
    if [ "$PTT_ARMED" = yes ]; then
        rigctl -m 2 -r "$RIG_ADDR" T 0 >/dev/null 2>&1 || true
        PTT_ARMED=no
    fi
}
trap 'ptt_off' EXIT INT TERM HUP

# PTT is basic functionality: the test runs by default.
if [ "$PTT_TEST" = yes ] && [ "$MESH_ONLY" != yes ] && [ "$CAT_OK" = yes ]; then
    say "PTT test (1 second transmission)"
    echo "The radio is keyed briefly now."
    PTT_BEFORE="$(LC_ALL=C rigctl -m 2 -r "$RIG_ADDR" t 2>/dev/null | tail -n 1)"
    PTT_ARMED=yes
    rigctl -m 2 -r "$RIG_ADDR" T 1 >/dev/null 2>&1 || true
    sleep 1
    PTT_DURING="$(LC_ALL=C rigctl -m 2 -r "$RIG_ADDR" t 2>/dev/null | tail -n 1)"
    rigctl -m 2 -r "$RIG_ADDR" T 0 >/dev/null 2>&1 || true
    PTT_ARMED=no
    sleep 1
    PTT_AFTER="$(LC_ALL=C rigctl -m 2 -r "$RIG_ADDR" t 2>/dev/null | tail -n 1)"
    if [ "$PTT_DURING" = "1" ] && [ "$PTT_AFTER" = "0" ]; then
        echo "PTT OK (during=1, after=0)."
    else
        warn "PTT test failed: before=$PTT_BEFORE during=$PTT_DURING after=$PTT_AFTER"
        echo "Please check CAT/PTT in the radio and the CI-V settings." >&2
        echo "The test can be skipped with --skip-ptt-test." >&2
        exit 1
    fi
elif [ "$PTT_TEST" = yes ] && [ "$MESH_ONLY" != yes ]; then
    if [ -n "$CM108_HID" ]; then
        warn "No CAT/rigctld: Direwolf uses the CM108 PTT line ($DIREWOLF_PTT, tested above if you confirmed it)."
    else
        warn "No CAT/rigctld: PTT test skipped. Direwolf uses the serial PTT line."
    fi
fi

dbg "choices: call ${CALL:-?}; ports $PORTS; radio ${RADIO_NAME:-?} $RADIO_ADDR model $RIG_MODEL; CAT ${SERIAL:-none} $SERIAL_BAUD; sound ${AUDIO:-none}; Direwolf PTT ${DIREWOLF_PTT:-none}${CM108_HID:+; CM108 $CM108_HID GPIO ${CM108_GPIO:-3} card ${CM108_CARD:-?}}"
if [ -f "${GCONF:-}" ]; then dbg_cmd grep -vE '^[[:space:]]*(;|#|$)' "$GCONF"; fi
if [ -f "${DWCONF:-}" ]; then dbg_cmd grep -vE '^[[:space:]]*(#|$)' "$DWCONF"; fi
echo "Debug log:        $SETUP_LOG"

if textual_usable; then
    UI_MODE="Textual"
else
    UI_MODE="curses"
fi

say "Done"
if [ -n "${GNOS_SETUP_REGROUPED:-}" ]; then
    warn "Please log out and log in once (new permission: $GNOS_SETUP_REGROUPED)."
fi
cat <<EOF

Start gnos with the desktop icon "gnos-ng" (opens in the browser).
Debug in terminal: $HERE/start.sh --terminal

UI:               $UI_MODE
$(if [ "$HAMNET" = yes ]; then
echo "HAMNET:           $HAMNET_HOST:$HAMNET_PORT ($([ "${HAMNET_OK:-no}" = yes ] && echo "answers" || echo "not reachable yet"), $([ -n "$HAMNET_KEY" ] && echo "key set" || echo "no key"))"
fi)
$(if [ "$HAMNET_ONLY" = yes ]; then
echo "Mode:             Hamnet only (MeshCom: ${MESH_NODE_CALL:-off})"
elif [ "$MESH_ONLY" = yes ]; then
echo "Mode:             MeshCom only (node ${MESH_NODE_CALL:-?}, ${MESH_NODE_IP:-?}, UDP RX ${MESH_NODE_PORT})"
else
if [ "$MESH_EN" = yes ]; then echo "MeshCom:          node ${MESH_NODE_CALL:-?} (${MESH_NODE_IP:-?}, UDP RX ${MESH_NODE_PORT})"
else echo "MeshCom:          off (no node given)"; fi
if [ "$NO_CAT" = yes ] || [ "${CAT_OK:-yes}" = no ]; then
echo "Radio:            no CAT cable"
else
echo "Radio:            ${RADIO_NAME:-Hamlib model $RIG_MODEL}"
fi
echo "Sound card:       ${AUDIO_LABEL:-$AUDIO}"
if [ "$PTT_VOX" = yes ]; then echo "PTT:              VOX"
elif [ "$RIGCTLD_OK" = yes ]; then echo "PTT:              via the CAT cable (tested above)"
else echo "PTT:              $DIREWOLF_PTT"; fi
echo "Radio ports:      $PORTS (active: ${PORTS_ACTIVE:-hf compatibility mode})"
[ "$PORTS" != hf ] && echo "AX.25:            $AX25_BAUD Bd with FX.25 (Direwolf)"
fi)
BBS (mail):       $(if [ -n "$MAILFWD" ]; then echo "$MAILFWD / HF $MAILFWD_HF via $MAILFWD_NODE"; else echo "off (own delivery)"; fi) (fixed; change in gnos.ini)
Start:            $HERE/start.sh
gnos config:      $GCONF
$(if [ "$MESH_ONLY" != yes ] && [ -n "$MCONF" ]; then
echo "Mercury config:   $MCONF"
fi)
$(if [ "$MESH_ONLY" != yes ] && [ -n "$DWCONF" ]; then
echo "Direwolf config:  $DWCONF"
fi)
Logs:             $LOG_DIR/
$(if [ "$MESH_ONLY" != yes ] && [ "$RIGCTLD_OK" = yes ]; then
if [ "$SHARED_RIG" = yes ]; then
echo "CAT (rigctld):    $RIG_ADDR of another program (shared, not changed)"
else
echo "CAT service:      rigctld-gnos.service ($RIG_ADDR)"
fi
fi)
$(if [ "$MESH_ONLY" != yes ] && [ "$PORTS" != vhf ]; then
echo "Mercury updates:  sudo apt update && sudo apt upgrade"
fi)

Note: on the first start the firewall may ask about telnet port 2323.
Access is local only (127.0.0.1) on purpose.

====================================================================
  NEXT STEP / STARTEN:
  - Desktop:  Click the desktop icon "gnos-ng" (starts in background,
              opens browser; stop via "Quit gnos" in web interface)
              (Desktop-Symbol "gnos-ng" anklicken; Beenden ueber
              "gnos beenden" in der Weboberflaeche)
  - Debug:    $HERE/start.sh --terminal
====================================================================
EOF

# Bei --service Systemdienst einrichten und direkt starten (ohne X/Terminalfenster);
# sonst auf dem lokalen Desktop (nicht per SSH, nicht bei --yes) im Hintergrund starten.
if [ "$SERVICE_MODE" = yes ] && [ "${GNOS_SETUP_TEST:-0}" != 1 ] && [ "$CHECK_ONLY" != yes ] && [ -x "$HERE/gnos-service.sh" ]; then
    "$HERE/gnos-service.sh" enable --config "$GCONF" --yes
elif [ "$SERVICE_MODE" != yes ] && [ "${ASSUME_YES:-no}" != yes ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] \
    && [ -z "${SSH_CONNECTION:-}${SSH_CLIENT:-}${SSH_TTY:-}" ] \
    && [ -z "${GNOS_NO_AUTOSTART:-}" ] \
    && ! (command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet gnos-ng.service 2>/dev/null); then
    if [ "$WEB" = no ]; then
        if command -v lxterminal >/dev/null 2>&1; then
            nohup lxterminal --title=gnos-ng --geometry=150x45 -e "$HERE/gnos-desktop.sh" >/dev/null 2>&1 &
        elif command -v x-terminal-emulator >/dev/null 2>&1; then
            nohup x-terminal-emulator -e "$HERE/gnos-desktop.sh" >/dev/null 2>&1 &
        elif command -v gio >/dev/null 2>&1 && [ -f "$APP_DIR/gnos-ng.desktop" ]; then
            nohup gio launch "$APP_DIR/gnos-ng.desktop" >/dev/null 2>&1 &
        fi
    else
        nohup "$HERE/gnos-desktop.sh" >/dev/null 2>&1 &
    fi
fi

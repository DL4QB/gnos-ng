#!/usr/bin/env bash
# Richtet den gnos-ng-Systemdienst (systemd + tmux) ein, aktiviert,
# deaktiviert, steuert ihn und fuehrt ein ausfuehrliches Offline-Debug-Log.
set -u

RAW_SOURCE="${BASH_SOURCE[0]}"
SCRIPT_DIR="$(cd "$(dirname "$RAW_SOURCE")" && pwd -L)"
SCRIPT_REAL="$(cd "$(dirname "$RAW_SOURCE")" && pwd -P)"
SERVICE_NAME="gnos-ng.service"
SERVICE_FILE="${GNOS_SERVICE_FILE:-/etc/systemd/system/$SERVICE_NAME}"
TMUX_SESSION="gnos"

# Fester Startpfad (Symlink nach Web-Update beibehalten).
LAUNCH_DIR="$SCRIPT_DIR"
if command -v python3 >/dev/null 2>&1 && [ -f "$SCRIPT_DIR/gnos_ng/service.py" ]; then
    _RESOLVED="$(PYTHONPATH="$SCRIPT_DIR" python3 -m gnos_ng.service resolve-dir "$SCRIPT_DIR" 2>/dev/null || true)"
    if [ -n "$_RESOLVED" ] && [ -d "$_RESOLVED" ]; then
        LAUNCH_DIR="$_RESOLVED"
    fi
fi

# Debug-Log so frueh wie moeglich festlegen (noch vor jeder Pruefung).
pick_log_file() {
    local cand
    for cand in \
        "$LAUNCH_DIR/gnos-service-debug.log" \
        "${XDG_DATA_HOME:-$HOME/.local/share}/gnos-ng/gnos-service-debug.log" \
        "/tmp/gnos-service-debug-$(id -un 2>/dev/null || echo user).log"; do
        mkdir -p "$(dirname "$cand")" 2>/dev/null || true
        if touch "$cand" 2>/dev/null; then
            echo "$cand"
            return 0
        fi
    done
    echo "/tmp/gnos-service-debug.log"
}

LOG_FILE="$(pick_log_file)"
rotate_log() {
    local sz=0
    if [ -f "$LOG_FILE" ]; then
        sz="$(wc -c < "$LOG_FILE" 2>/dev/null || echo 0)"
        if [ "$sz" -gt 2097152 ] 2>/dev/null; then
            mv -f "$LOG_FILE" "${LOG_FILE}.1" 2>/dev/null || true
        fi
    fi
}
rotate_log

log() {
    printf '%s [%d] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$$" "$*" >>"$LOG_FILE" 2>/dev/null || true
}
log_block() {
    local label="$1"
    log "---- $label"
    while IFS= read -r _ln; do
        printf '  %s\n' "$_ln" >>"$LOG_FILE" 2>/dev/null || true
    done
}
say()  { printf '\033[1;32m==> %s\033[0m\n' "$*"; log "MSG: $*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*" >&2; log "WARN: $*"; }
die()  {
    printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2
    printf 'Debug log: %s\n' "$LOG_FILE" >&2
    log "ERROR: $*"
    exit 1
}

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
else
    SUDO="sudo"
fi

log "============================================================"
log "CMD: $0 $*"
log "USER=$(id -un 2>/dev/null || echo ?) UID=$(id -u) GID=$(id -g) HOME=${HOME:-} PWD=${PWD:-}"
log "RAW_SOURCE=$RAW_SOURCE SCRIPT_DIR=$SCRIPT_DIR SCRIPT_REAL=$SCRIPT_REAL LAUNCH_DIR=$LAUNCH_DIR"
log "ENV: DISPLAY=${DISPLAY:-} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-} SSH=${SSH_CONNECTION:-} TMUX=${TMUX:-} XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-}"
log "UNAME: $(uname -a 2>/dev/null || true)"
if [ -r /etc/os-release ]; then
    log "OS: $(grep '^PRETTY_NAME=' /etc/os-release 2>/dev/null || true)"
fi
log "PYTHON3=$(command -v python3 2>/dev/null || echo MISSING) ($(python3 -V 2>&1 || true))"
log "TMUX_BIN=$(command -v tmux 2>/dev/null || echo MISSING) ($(tmux -V 2>&1 || true))"
log "SYSTEMCTL=$(command -v systemctl 2>/dev/null || echo MISSING)"

usage() {
    cat <<EOF
Usage: ./$(basename "$0") <command> [options]

Commands:
  enable    Install, enable at boot, and start $SERVICE_NAME (installs tmux if needed)
  disable   Stop and disable $SERVICE_NAME (removes managed unit)
  start     Start $SERVICE_NAME
  stop      Stop $SERVICE_NAME
  restart   Restart $SERVICE_NAME
  status    Show service, tmux session, and web status
  attach    Open the running gnos terminal in tmux (detach with Ctrl+b d)
  logs      Show service debug log and systemd journal (use -f to follow)

Options:
  --config, -c FILE   Explicit gnos.ini path
  --args "ARGS"       Extra arguments for gnos (e.g. "--no-mercury")
  --no-start          With enable: configure and enable without starting now
  --yes, -y           Answer confirmations with yes (stop conflicting gnos)
  --follow, -f        With logs: follow live log output
  -h, --help          Show this help

Debug log: $LOG_FILE
EOF
}

CMD=""
CFG_ARG=""
EXTRA_ARGS=""
NO_START=no
ASSUME_YES=no
FOLLOW=no

set_cmd() {
    local next="$1"
    if [ -n "$CMD" ]; then
        log "ERROR: conflicting commands '$CMD' and '$next'"
        printf '\033[1;31mERROR: %s\033[0m\n' "Only one command can be given (got '$CMD' and '$next')." >&2
        usage >&2
        printf 'Debug log: %s\n' "$LOG_FILE" >&2
        exit 2
    fi
    CMD="$next"
}

while [ $# -gt 0 ]; do
    case "$1" in
        enable|--enable|activate|on|install)
            set_cmd enable; shift ;;
        disable|--disable|deactivate|off|uninstall|remove)
            set_cmd disable; shift ;;
        start|--start)
            set_cmd start; shift ;;
        stop|--stop)
            set_cmd stop; shift ;;
        restart|--restart)
            set_cmd restart; shift ;;
        status|--status)
            set_cmd status; shift ;;
        attach|--attach|tmux|terminal|console|view)
            set_cmd attach; shift ;;
        logs|--logs|log|journal)
            set_cmd logs; shift ;;
        _run)
            set_cmd _run; shift ;;
        --config|-c)
            if [ $# -lt 2 ] || [ -z "${2:-}" ] || [[ "${2:-}" == -* ]]; then
                log "ERROR: missing value after $1"
                printf '\033[1;31mERROR: %s\033[0m\n' "Missing configuration file path after $1." >&2
                printf 'Debug log: %s\n' "$LOG_FILE" >&2
                exit 2
            fi
            CFG_ARG="$2"; shift 2 ;;
        --config=*)
            CFG_ARG="${1#*=}"
            [ -n "$CFG_ARG" ] || { log "ERROR: empty --config="; exit 2; }
            shift ;;
        --args)
            if [ $# -lt 2 ]; then
                log "ERROR: missing value after --args"
                printf '\033[1;31mERROR: %s\033[0m\n' "Missing argument string after --args." >&2
                printf 'Debug log: %s\n' "$LOG_FILE" >&2
                exit 2
            fi
            EXTRA_ARGS="$2"; shift 2 ;;
        --args=*)
            EXTRA_ARGS="${1#*=}"; shift ;;
        --no-start)
            NO_START=yes; shift ;;
        --yes|-y)
            ASSUME_YES=yes; shift ;;
        --follow|-f)
            FOLLOW=yes; shift ;;
        -h|--help|help)
            usage; exit 0 ;;
        *)
            log "ERROR: unknown option or command: $1"
            printf '\033[1;31mERROR: %s\033[0m\n' "Unknown option or command: $1" >&2
            usage >&2
            exit 2 ;;
    esac
done

require_linux_systemd() {
    [ "$(uname -s)" = "Linux" ] || die "Systemd service management is only supported on Linux."
    command -v systemctl >/dev/null 2>&1 || die "systemctl not found (systemd is required)."
    if [ "${GNOS_SERVICE_TEST:-0}" != "1" ] && [ ! -d /run/systemd/system ]; then
        die "systemd is not running as init (no /run/systemd/system). System service cannot be used here."
    fi
    command -v python3 >/dev/null 2>&1 || die "python3 is missing."
}

require_sudo() {
    if [ "$(id -u)" -eq 0 ]; then
        return 0
    fi
    command -v sudo >/dev/null 2>&1 || die "sudo is missing; please install sudo or manage the unit as root."
    if $SUDO -n true >/dev/null 2>&1; then
        log "sudo check: passwordless OK"
        return 0
    fi
    if [ -t 0 ]; then
        say "Administrator rights (sudo) required"
        $SUDO -v || die "sudo authentication failed."
        log "sudo check: interactive auth OK"
        return 0
    fi
    die "sudo requires a password and no interactive terminal is available."
}

confirm_yes() {
    local prompt="$1"
    [ "$ASSUME_YES" = yes ] && return 0
    if [ ! -t 0 ]; then
        return 1
    fi
    local ans
    read -r -p "$prompt [y/N] " ans
    case "${ans,,}" in
        y|yes|j|ja) return 0 ;;
        *) return 1 ;;
    esac
}

ensure_tmux() {
    if command -v tmux >/dev/null 2>&1; then
        log "tmux available: $(command -v tmux) ($(tmux -V 2>&1 || true))"
        return 0
    fi
    say "Installing tmux (required to view the service terminal later)"
    require_sudo
    if command -v apt-get >/dev/null 2>&1; then
        log "Installing tmux via apt-get"
        if ! $SUDO apt-get update -qq </dev/null >>"$LOG_FILE" 2>&1; then
            warn "apt-get update returned a warning; continuing with install attempt (see $LOG_FILE)"
        fi
        if ! $SUDO apt-get install -y tmux </dev/null >>"$LOG_FILE" 2>&1; then
            tail -n 20 "$LOG_FILE" >&2 || true
            die "Could not install tmux via apt-get. Install manually with: sudo apt-get install -y tmux"
        fi
    elif command -v dnf >/dev/null 2>&1; then
        $SUDO dnf install -y tmux </dev/null >>"$LOG_FILE" 2>&1 \
            || die "Could not install tmux via dnf. Install tmux manually."
    elif command -v pacman >/dev/null 2>&1; then
        $SUDO pacman -S --noconfirm tmux </dev/null >>"$LOG_FILE" 2>&1 \
            || die "Could not install tmux via pacman. Install tmux manually."
    elif command -v zypper >/dev/null 2>&1; then
        $SUDO zypper --non-interactive install tmux </dev/null >>"$LOG_FILE" 2>&1 \
            || die "Could not install tmux via zypper. Install tmux manually."
    else
        die "tmux is not installed and no supported package manager (apt-get/dnf/pacman/zypper) was found."
    fi
    command -v tmux >/dev/null 2>&1 || die "tmux is still missing after installation."
    log "tmux installed: $(tmux -V 2>&1 || true)"
}

dump_systemd_diagnostics() {
    log "Collecting systemd diagnostics for $SERVICE_NAME"
    if command -v systemctl >/dev/null 2>&1; then
        systemctl status "$SERVICE_NAME" --no-pager -l 2>&1 | log_block "systemctl status $SERVICE_NAME"
    fi
    if command -v journalctl >/dev/null 2>&1; then
        journalctl -u "$SERVICE_NAME" -n 50 --no-pager 2>&1 | log_block "journalctl -u $SERVICE_NAME"
    fi
    if command -v tmux >/dev/null 2>&1; then
        tmux list-sessions 2>&1 | log_block "tmux list-sessions"
    fi
}

inspect_json() {
    local -a args=(inspect --dir "$SCRIPT_DIR")
    [ -n "$CFG_ARG" ] && args+=(--config "$CFG_ARG")
    [ -n "$EXTRA_ARGS" ] && args+=(--args "$EXTRA_ARGS")
    PYTHONPATH="$LAUNCH_DIR" python3 -m gnos_ng.service "${args[@]}"
}

json_field() {
    local json_str="$1" expr="$2"
    INSPECT_JSON="$json_str" python3 -I -c "import json,os; d=json.loads(os.environ['INSPECT_JSON']); $expr"
}

wait_service_healthy() {
    local i active has_sess
    for i in $(seq 1 20); do
        active=no
        has_sess=no
        systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null && active=yes
        if command -v tmux >/dev/null 2>&1 && tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
            has_sess=yes
        fi
        if [ "$active" = yes ] && [ "$has_sess" = yes ]; then
            sleep 1.5
            if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
                log "Service health check passed (active=yes, tmux=yes after ${i}x0.5s)"
                return 0
            fi
            break
        fi
        sleep 0.5
    done
    log "Service health check failed (active=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || echo ?), tmux=$(tmux has-session -t "=$TMUX_SESSION" 2>/dev/null && echo yes || echo no))"
    dump_systemd_diagnostics
    systemctl status "$SERVICE_NAME" --no-pager -n 12 2>&1 || true
    return 1
}

cmd_status() {
    local svc_exists=no svc_enabled="not-found" svc_active="inactive" tmux_state="none"
    local unit_wd="" unit_user=""
    if [ -f "$SERVICE_FILE" ]; then
        svc_exists=yes
        unit_wd="$(grep -E '^WorkingDirectory=' "$SERVICE_FILE" 2>/dev/null | head -n1 | cut -d= -f2- || true)"
        unit_user="$(grep -E '^User=' "$SERVICE_FILE" 2>/dev/null | head -n1 | cut -d= -f2- || true)"
    fi
    if command -v systemctl >/dev/null 2>&1; then
        svc_enabled="$(systemctl is-enabled "$SERVICE_NAME" 2>/dev/null)" || svc_enabled="${svc_enabled:-disabled}"
        svc_active="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null)" || svc_active="${svc_active:-inactive}"
    fi
    if command -v tmux >/dev/null 2>&1 && tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        tmux_state="running (session '$TMUX_SESSION')"
    elif ! command -v tmux >/dev/null 2>&1; then
        tmux_state="tmux not installed"
    fi
    echo "Service unit:   $SERVICE_NAME ($svc_exists${unit_wd:+, dir=$unit_wd}${unit_user:+, user=$unit_user})"
    echo "Autostart:      $svc_enabled"
    echo "State:          $svc_active"
    echo "tmux session:   $tmux_state"
    echo "Install dir:    $LAUNCH_DIR"
    echo "Debug log:      $LOG_FILE"
    log "Status: exists=$svc_exists enabled=$svc_enabled active=$svc_active tmux=$tmux_state"
}

cmd_enable() {
    require_linux_systemd
    if [ "$(id -u)" -eq 0 ]; then
        die "Please run as your normal user (without sudo): ./$(basename "$0") enable"
    fi
    say "Enabling gnos-ng system service ($SERVICE_NAME)"

    local info ok err
    info="$(inspect_json)" || true
    log "Inspect output: $info"
    ok="$(json_field "$info" "print('yes' if d.get('ok') else 'no')" 2>/dev/null || echo no)"
    if [ "$ok" != yes ]; then
        err="$(json_field "$info" "print(d.get('error','inspection failed'))" 2>/dev/null || echo "$info")"
        die "$err"
    fi

    local launch_dir cfg_path unit_text existing_exists existing_managed existing_wd missing_groups web_en web_url
    launch_dir="$(json_field "$info" "print(d['launch_dir'])")"
    cfg_path="$(json_field "$info" "print(d['config_path'])")"
    unit_text="$(json_field "$info" "print(d['unit_text'], end='')")"
    existing_exists="$(json_field "$info" "print('yes' if d['unit']['exists'] else 'no')")"
    existing_managed="$(json_field "$info" "print('yes' if d['unit']['managed'] else 'no')")"
    existing_wd="$(json_field "$info" "print(d['unit']['working_dir'])")"
    missing_groups="$(json_field "$info" "print(','.join(d.get('missing_groups', [])))")"
    web_en="$(json_field "$info" "print('yes' if d['web']['enabled'] else 'no')")"
    web_url="$(json_field "$info" "print(d['web']['local_url'])")"

    if [ -n "$missing_groups" ]; then
        warn "User $(id -un) is missing radio groups: $missing_groups (run: sudo usermod -aG $missing_groups $(id -un), then re-login)."
    fi

    if [ "$existing_exists" = yes ] && { [ "$existing_managed" != yes ] || { [ -n "$existing_wd" ] && [ "$existing_wd" != "$launch_dir" ]; }; }; then
        warn "Existing $SERVICE_FILE belongs to '${existing_wd:-custom unit}' (not $launch_dir)."
        if ! confirm_yes "Replace existing $SERVICE_FILE with this installation ($launch_dir)?"; then
            die "Aborted without modifying $SERVICE_FILE."
        fi
    fi

    require_sudo
    ensure_tmux

    local conflict_count conflict_pids conflict_desc
    conflict_count="$(json_field "$info" "print(len(d.get('conflicts', [])))")"
    if [ "$conflict_count" -gt 0 ]; then
        conflict_pids="$(json_field "$info" "print(' '.join(str(c['pid']) for c in d['conflicts']))")"
        conflict_desc="$(json_field "$info" "print('; '.join(f\"PID {c['pid']} ({c['reason']})\" for c in d['conflicts']))")"
        warn "gnos-ng is already running outside systemd: $conflict_desc"
        if ! confirm_yes "Stop the running gnos-ng cleanly now (only if no radio TX is active)?"; then
            die "Stop the running gnos-ng first, then re-run: ./$(basename "$0") enable"
        fi
        log "Stopping conflicting processes: $conflict_pids"
        if ! PYTHONPATH="$launch_dir" python3 -m gnos_ng.service stop-conflicts --timeout 15 $conflict_pids >>"$LOG_FILE" 2>&1; then
            die "Running gnos-ng process(es) ($conflict_pids) did not stop cleanly in time. Stop them manually first."
        fi
        log "Conflicting processes stopped cleanly"
    fi

    if ! systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null && tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        warn "An independent tmux session '$TMUX_SESSION' already exists outside $SERVICE_NAME."
        if confirm_yes "Close that old tmux session '$TMUX_SESSION'?"; then
            tmux kill-session -t "=$TMUX_SESSION" >>"$LOG_FILE" 2>&1 || true
        else
            die "Existing tmux session '$TMUX_SESSION' blocks service startup."
        fi
    fi

    PYTHONPATH="$launch_dir" python3 -m gnos_ng.service patch-start-sh "$launch_dir" >>"$LOG_FILE" 2>&1 || true
    chmod +x "$launch_dir/gnos-service.sh" 2>/dev/null || true

    log "Writing unit file to $SERVICE_FILE"
    printf '%s\n' "$unit_text" | $SUDO tee "$SERVICE_FILE" >/dev/null || die "Failed to write $SERVICE_FILE"
    $SUDO chmod 644 "$SERVICE_FILE" || true
    $SUDO systemctl daemon-reload >>"$LOG_FILE" 2>&1 || die "systemctl daemon-reload failed."
    $SUDO systemctl enable "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 || die "systemctl enable $SERVICE_NAME failed."
    log "Unit enabled: $SERVICE_NAME"

    if [ "$NO_START" = yes ]; then
        say "$SERVICE_NAME enabled (not started due to --no-start)"
        echo "Start now:       ./$(basename "$0") start"
        echo "Debug log:       $LOG_FILE"
        return 0
    fi

    say "Starting $SERVICE_NAME"
    if ! $SUDO systemctl restart "$SERVICE_NAME" >>"$LOG_FILE" 2>&1; then
        dump_systemd_diagnostics
        die "systemctl restart $SERVICE_NAME failed."
    fi

    if ! wait_service_healthy; then
        die "$SERVICE_NAME failed to stay running (see $LOG_FILE and journalctl -u $SERVICE_NAME)."
    fi

    say "$SERVICE_NAME is enabled and running"
    echo "  Config:         $cfg_path"
    if [ "$web_en" = yes ]; then
        echo "  Web interface:  $web_url"
    else
        echo "  Web interface:  disabled in gnos.ini"
    fi
    echo "  Show terminal:  tmux attach -t $TMUX_SESSION   (or: ./$(basename "$0") attach)"
    echo "  Detach again:   Ctrl+b, then d   (keeps service running)"
    echo "  Disable later:  ./$(basename "$0") disable"
    echo "  Debug log:      $LOG_FILE"
}

cmd_disable() {
    require_linux_systemd
    say "Disabling gnos-ng system service ($SERVICE_NAME)"
    local active="no" enabled="no" exists="no" managed="no"
    systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null && active=yes
    systemctl is-enabled --quiet "$SERVICE_NAME" 2>/dev/null && enabled=yes
    [ -f "$SERVICE_FILE" ] && exists=yes
    if [ "$exists" = yes ] && grep -qF "# Managed by gnos-service.sh" "$SERVICE_FILE" 2>/dev/null; then
        managed=yes
    fi
    log "Disable check: active=$active enabled=$enabled exists=$exists managed=$managed"

    if [ "$active" = no ] && [ "$enabled" = no ] && [ "$exists" = no ]; then
        echo "  $SERVICE_NAME is already disabled and not installed."
        echo "  Debug log: $LOG_FILE"
        return 0
    fi

    require_sudo
    if [ "$active" = yes ]; then
        echo "  Stopping $SERVICE_NAME ..."
        $SUDO systemctl stop "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 \
            || warn "systemctl stop returned non-zero (continuing)"
    fi
    if [ "$enabled" = yes ] || [ "$exists" = yes ]; then
        $SUDO systemctl disable "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 || true
    fi
    if [ "$managed" = yes ]; then
        $SUDO rm -f "$SERVICE_FILE" >>"$LOG_FILE" 2>&1 || die "Failed to remove $SERVICE_FILE"
        $SUDO systemctl daemon-reload >>"$LOG_FILE" 2>&1 || true
        $SUDO systemctl reset-failed "$SERVICE_NAME" >/dev/null 2>&1 || true
        say "$SERVICE_NAME stopped, disabled, and removed"
    elif [ "$exists" = yes ]; then
        $SUDO systemctl daemon-reload >>"$LOG_FILE" 2>&1 || true
        warn "$SERVICE_FILE is a custom unit (not created by gnos-service.sh); disabled at boot without deleting the file."
    else
        say "$SERVICE_NAME disabled"
    fi
    echo "  Start manually anytime: ./start.sh"
    echo "  Re-enable service:      ./$(basename "$0") enable"
    echo "  Debug log:              $LOG_FILE"
}

cmd_start() {
    require_linux_systemd
    [ -f "$SERVICE_FILE" ] || die "$SERVICE_NAME is not installed yet. Run: ./$(basename "$0") enable"
    if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
        say "$SERVICE_NAME is already running"
        cmd_status
        return 0
    fi
    local info ok conflict_count conflict_pids
    info="$(inspect_json)" || true
    ok="$(json_field "$info" "print('yes' if d.get('ok') else 'no')" 2>/dev/null || echo no)"
    if [ "$ok" = yes ]; then
        conflict_count="$(json_field "$info" "print(len(d.get('conflicts', [])))")"
        if [ "$conflict_count" -gt 0 ]; then
            conflict_pids="$(json_field "$info" "print(' '.join(str(c['pid']) for c in d['conflicts']))")"
            warn "gnos-ng is already running outside systemd (PID $conflict_pids)."
            if ! confirm_yes "Stop it cleanly and start $SERVICE_NAME instead?"; then
                die "Stop the running gnos-ng first, then run ./$(basename "$0") start"
            fi
            PYTHONPATH="$LAUNCH_DIR" python3 -m gnos_ng.service stop-conflicts --timeout 15 $conflict_pids >>"$LOG_FILE" 2>&1 \
                || die "Could not stop existing gnos-ng process(es)."
        fi
    fi
    require_sudo
    ensure_tmux
    say "Starting $SERVICE_NAME"
    $SUDO systemctl start "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 || { dump_systemd_diagnostics; die "systemctl start $SERVICE_NAME failed."; }
    wait_service_healthy || die "$SERVICE_NAME did not stay active."
    say "$SERVICE_NAME started"
    echo "  Show terminal:  tmux attach -t $TMUX_SESSION   (or: ./$(basename "$0") attach)"
    echo "  Debug log:      $LOG_FILE"
}

cmd_stop() {
    require_linux_systemd
    if ! systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
        echo "$SERVICE_NAME is already stopped."
        return 0
    fi
    require_sudo
    say "Stopping $SERVICE_NAME"
    $SUDO systemctl stop "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 || { dump_systemd_diagnostics; die "systemctl stop $SERVICE_NAME failed."; }
    say "$SERVICE_NAME stopped"
}

cmd_restart() {
    require_linux_systemd
    [ -f "$SERVICE_FILE" ] || die "$SERVICE_NAME is not installed yet. Run: ./$(basename "$0") enable"
    require_sudo
    ensure_tmux
    say "Restarting $SERVICE_NAME"
    $SUDO systemctl restart "$SERVICE_NAME" >>"$LOG_FILE" 2>&1 || { dump_systemd_diagnostics; die "systemctl restart $SERVICE_NAME failed."; }
    wait_service_healthy || die "$SERVICE_NAME did not stay active after restart."
    say "$SERVICE_NAME restarted"
}

cmd_attach() {
    command -v tmux >/dev/null 2>&1 || die "tmux is not installed. Run: ./$(basename "$0") enable"
    if [ ! -t 0 ] || [ ! -t 1 ]; then
        die "attach requires an interactive terminal (TTY)."
    fi
    if ! tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        local st="unknown"
        command -v systemctl >/dev/null 2>&1 && st="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || echo inactive)"
        log "attach failed: no tmux session '$TMUX_SESSION' (service state: $st)"
        die "No running tmux session '$TMUX_SESSION' found (service state: $st). Start with: ./$(basename "$0") start"
    fi
    log "Attaching to tmux session '$TMUX_SESSION'"
    if [ -z "${TERM:-}" ] || [ "${TERM:-}" = "dumb" ]; then
        export TERM=xterm-256color
    fi
    if [ -n "${TMUX:-}" ]; then
        tmux switch-client -t "=$TMUX_SESSION" 2>/dev/null && exit 0
        exec env -u TMUX tmux attach-session -t "=$TMUX_SESSION"
    fi
    exec tmux attach-session -t "=$TMUX_SESSION"
}

cmd_logs() {
    echo "=== Service Debug Log: $LOG_FILE ==="
    tail -n 40 "$LOG_FILE" 2>/dev/null || echo "(empty)"
    if command -v journalctl >/dev/null 2>&1; then
        echo ""
        echo "=== systemd journal ($SERVICE_NAME) ==="
        if [ "$FOLLOW" = yes ]; then
            journalctl -u "$SERVICE_NAME" -n 40 -f
        else
            journalctl -u "$SERVICE_NAME" -n 40 --no-pager
        fi
    fi
}

cmd_internal_run() {
    log "=== _run started (LAUNCH_DIR=$LAUNCH_DIR, CONFIG=${GNOS_SERVICE_CONFIG:-}) ==="
    if ! command -v tmux >/dev/null 2>&1; then
        log "FATAL: tmux binary missing inside _run"
        echo "gnos-service _run: tmux is missing" >&2
        exit 1
    fi
    if [ ! -d "$LAUNCH_DIR" ] || [ ! -f "$LAUNCH_DIR/gnos_ng/__init__.py" ]; then
        log "FATAL: invalid LAUNCH_DIR=$LAUNCH_DIR"
        echo "gnos-service _run: invalid launch dir $LAUNCH_DIR" >&2
        exit 1
    fi
    cd "$LAUNCH_DIR" || exit 1

    local py_bin="${GNOS_PYTHON:-python3}"
    local cfg_path="${GNOS_SERVICE_CONFIG:-}"
    local rc_file="/tmp/gnos-service-rc-$(id -u)-$$"
    rm -f "$rc_file"

    local inner_cmd=""
    if [ -r "$LAUNCH_DIR/start.sh" ]; then
        chmod +x "$LAUNCH_DIR/start.sh" 2>/dev/null || true
        printf -v inner_cmd 'export GNOS_SERVICE=1 GNOS_SERVICE_UNIT=%q GNOS_NO_BROWSER=1; %q --service' \
            "$SERVICE_NAME" "$LAUNCH_DIR/start.sh"
        if [ -n "${GNOS_SERVICE_ARGS:-}" ]; then
            inner_cmd="$inner_cmd $GNOS_SERVICE_ARGS"
        fi
    else
        [ -n "$cfg_path" ] || { log "FATAL: no start.sh and no GNOS_SERVICE_CONFIG"; exit 1; }
        printf -v inner_cmd 'export GNOS_SERVICE=1 GNOS_SERVICE_UNIT=%q GNOS_NO_BROWSER=1; %q -m gnos_ng --config %q --service' \
            "$SERVICE_NAME" "$py_bin" "$cfg_path"
        if [ -n "${GNOS_SERVICE_ARGS:-}" ]; then
            inner_cmd="$inner_cmd $GNOS_SERVICE_ARGS"
        fi
    fi
    printf -v inner_cmd '%s; echo $? > %q' "$inner_cmd" "$rc_file"

    tmux kill-session -t "=$TMUX_SESSION" 2>/dev/null || true
    log "Launching tmux session '$TMUX_SESSION': $inner_cmd"
    if ! tmux new-session -d -s "$TMUX_SESSION" -x 140 -y 42 "bash -c $(printf '%q' "$inner_cmd")"; then
        log "FATAL: tmux new-session failed"
        exit 1
    fi
    tmux set-option -t "=$TMUX_SESSION" status-right " gnos-ng | Detach: Ctrl+b d " >/dev/null 2>&1 || true

    local stopping=0
    stop_gracefully() {
        trap '' TERM INT HUP
        stopping=1
        log "_run received stop signal; terminating tmux session '$TMUX_SESSION' gracefully"
        local pane_pid
        pane_pid="$(tmux list-panes -t "=$TMUX_SESSION" -F '#{pane_pid}' 2>/dev/null | head -n1 || true)"
        if [ -n "$pane_pid" ]; then
            "$py_bin" - "$pane_pid" <<'PY' || true
import os
import signal
import sys
from pathlib import Path
from gnos_ng.startcheck import _is_gnos_process, _read_args

pending = [int(sys.argv[1])]
while pending:
    pid = pending.pop()
    if _is_gnos_process(_read_args("/proc", str(pid))):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        continue
    try:
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    except OSError:
        continue
    pending.extend(map(int, children))
PY
        fi
        while tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; do
            sleep 0.3
        done
        rm -f "$rc_file"
        log "_run stopped cleanly"
        exit 0
    }
    trap stop_gracefully TERM INT HUP

    while tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; do
        sleep 1
    done

    local child_rc=1
    if [ -r "$rc_file" ]; then
        child_rc="$(tr -cd '0-9' < "$rc_file" || echo 1)"
        rm -f "$rc_file"
    fi
    log "_run: tmux session '$TMUX_SESSION' ended unexpectedly (child_rc=${child_rc:-?})"
    if [ "${stopping:-0}" -eq 1 ]; then
        exit 0
    fi
    exit 1
}

if [ -z "$CMD" ]; then
    cmd_status
    echo ""
    usage
    exit 0
fi

case "$CMD" in
    enable)  cmd_enable ;;
    disable) cmd_disable ;;
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    attach)  cmd_attach ;;
    logs)    cmd_logs ;;
    _run)    cmd_internal_run ;;
esac

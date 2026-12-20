"""Kommandozeilen-Einstieg fuer gnos-ng."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .app import GnosApp
from .config import Config
from .startcheck import StartCheckError, acquire_data_locks
from .util import setup_logging


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="gnos-ng",
        description="Native Linux reimplementation of gnos over Mercury",
    )
    p.add_argument("--config", "-c", metavar="FILE", help="INI configuration")
    p.add_argument("--callsign", metavar="CALL[-SSID]", help="own callsign")
    p.add_argument("--mercury", metavar="HOST:PORT", help="Mercury KISS TCP endpoint")
    p.add_argument("--no-mercury", "--nomercury", dest="no_mercury", action="store_true",
                   help="start without Mercury/radio (MeshCom, mail, telnet only); "
                        "only for this run, gnos.ini stays unchanged")
    p.add_argument("--modem", choices=["auto", "mercury", "ax25", "direwolf"],
                   default=None,
                   help="force the radio operating mode for this run: "
                        "'mercury' (HF, Mercury/VARA) or 'ax25' (Direwolf/KISS, "
                        "alias 'direwolf'), even with 'modem = auto'; ports "
                        "of the other kind stay off. 'auto' (default) uses "
                        "gnos.ini. gnos.ini stays unchanged")
    p.add_argument("--fake", dest="fake", action="store_true", default=None,
                   help="switch fake traffic in the monitor on")
    p.add_argument("--no-fake", dest="fake", action="store_false",
                   help="switch fake traffic in the monitor off")
    p.add_argument("--headless", action="store_true",
                   help="without curses, line based (for tests/tmux)")
    p.add_argument("--background", action="store_true",
                   help="run in the background without a terminal window (web interface)")
    p.add_argument("--terminal", action="store_true",
                   help="force the terminal UI (curses/textual)")
    p.add_argument("--service", action="store_true",
                   help="run via systemd service (no terminal window, even without X)")
    p.add_argument("--init-config", metavar="FILE", nargs="?", const="gnos.ini",
                   help="write a sample configuration and exit")
    p.add_argument("--print-config", action="store_true",
                   help="print the effective configuration and exit")
    p.add_argument("--web", dest="web", action="store_true", default=None,
                   help="start the web interface for this run ([web] enabled)")
    p.add_argument("--no-web", dest="web", action="store_false",
                   help="no web interface for this run")
    p.add_argument("--web-passwd", action="store_true",
                   help="set the web interface password (asks twice) and exit")
    p.add_argument("--restore", metavar="FILE",
                   help="restore a .gnosbackup archive into this installation (GNOS must be stopped) and exit")
    p.add_argument("--no-color", action="store_true", help="no colours")
    p.add_argument("--msg-all", dest="msg_all", action="store_true",
                   help="show every start message (default: one summary line)")
    p.add_argument("--ui", choices=["curses", "textual", "auto"], default=None,
                   help="screen: auto (default), curses or textual")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--version", action="version", version=f"gnos-ng {__version__}")
    return p.parse_args(argv)


def apply_overrides(cfg: Config, args: argparse.Namespace) -> None:
    # Kommandozeilen-Schalter gelten nur fuer diesen Lauf und duerfen bei
    # einem spaeteren "set ..." (cfg.save) nicht in die INI geschrieben werden
    # (Befund H29).
    dirty_before = set(cfg._dirty)
    if args.callsign:
        call = args.callsign.strip().upper()
        base, _, ssid = call.partition("-")
        cfg.set("station", "callsign", base)
        if ssid:
            cfg.set("station", "ssid", ssid)
    if args.mercury:
        host, _, port = args.mercury.partition(":")
        if host:
            cfg.set("mercury", "host", host)
        if port:
            cfg.set("mercury", "port", port)
    if args.fake is not None:
        cfg.set("ui", "fake_traffic", "yes" if args.fake else "no")
    forced = normalise_force_modem(getattr(args, "modem", None))
    if forced:
        # Nur fuer diesen Lauf, nicht in gnos.ini.
        cfg.force_modem = forced
    if getattr(args, "no_mercury", False):
        cfg.set("mercury", "transport", "none")
        cfg.no_mercury_override = True
    if getattr(args, "web", None) is not None:
        cfg.web_override = bool(args.web)      # nur dieser Lauf, nicht in die INI
    elif (getattr(args, "background", False) or (
        getattr(args, "service", False) and not (os.environ.get("TMUX") and _controlling_tty())
    )) and not getattr(args, "terminal", False):
        cfg.web_override = True                # Hintergrundbetrieb erzwingt Weboberflaeche
    cfg._dirty = dirty_before
    # Startbildschirm: nur Zusammenfassung und Probleme, ausser --msg-all.
    cfg.quiet_start = not getattr(args, "msg_all", False)


def normalise_force_modem(value) -> str:
    """``--modem``: ``mercury`` oder ``direwolf`` (``ax25``), sonst ``""``."""
    value = (value or "").strip().lower()
    if value in ("ax25", "direwolf", "kiss"):
        return "direwolf"
    if value == "mercury":
        return "mercury"
    return ""


def set_web_password(cfg: Config) -> int:
    """``--web-passwd``: Passwort zweimal verdeckt abfragen, Hash speichern."""
    import getpass
    from .web import auth
    try:
        first = getpass.getpass("New web password (min 8 chars, 2 special chars): ")
        why = auth.web_password_problem(first)
        if why:
            print(f"Not set: {why}.", file=sys.stderr)
            return 1
        if getpass.getpass("Repeat password: ") != first:
            print("Not set: the two entries differ.", file=sys.stderr)
            return 1
    except (EOFError, KeyboardInterrupt):
        print("\nPassword unchanged.", file=sys.stderr)
        return 1
    cfg.set("web", "password_hash", auth.hash_password(first))
    cfg.set("web", "password_change_required", "no")
    try:
        cfg.save()
    except OSError as exc:
        print(f"Could not save {cfg.path}: {exc}", file=sys.stderr)
        return 1
    print(f"Web password saved in {cfg.path}.")
    return 0


class HeadlessUI:
    """Einfache zeilenorientierte Oberflaeche fuer Tests und tmux."""

    def __init__(self, app: GnosApp) -> None:
        self.app = app
        self.seen: dict[int, int] = {}
        self.running = False

    def _dump_new(self) -> None:
        win = self.app.win
        key = win.index
        start = self.seen.get(key, 0)
        lines = win.snapshot_lines()
        new = win.seq - start
        if new <= 0:
            return
        if new > len(lines) or getattr(win, "readonly", False):
            # Das Broadcast-Fenster wird komplett neu aufgebaut (neueste oben);
            # seq zaehlt dort Neuaufbauten, nicht Zeilen.
            new = len(lines)
        for text, tag in lines[-new:]:
            print(f"  {text}")
        self.seen[key] = win.seq

    def run(self) -> None:
        app = self.app
        app.start()
        self.running = True
        print(app.cfg.describe())
        print("Headless mode. 'help' for commands, 'quit' to end.")
        try:
            while app.running and self.running:
                self._dump_new()
                try:
                    line = input(app.prompt())
                except EOFError:
                    # Ohne Eingabe (Dienst ohne tmux): mit Weboberflaeche
                    # weiterlaufen, bis gnos beendet wird.
                    if app.web is not None and app.web.running:
                        while app.running and not app._stop.wait(1.0):
                            self._dump_new()
                    break
                except KeyboardInterrupt:
                    print()
                    app.cancel_mode()
                    continue
                if line.strip().lower() in ("quit", "exit"):
                    break
                app.submit(line)
                time.sleep(0.05)
        finally:
            app.stop()
            self._dump_new()
            print("gnos-ng ended.")


def main(argv: list[str] | None = None) -> int:
    raw_args = list(argv or sys.argv[1:])
    args = parse_args(raw_args)
    from . import background
    if args.restore:
        cfg = Config(args.config)
        from . import userbackup
        try:
            res = userbackup.restore_archive(args.restore, cfg.path, check_locks=True)
        except userbackup.BackupError as exc:
            print(f"gnos-ng: restore failed: {exc}", file=sys.stderr)
            return 1
        print(f"Backup restored: {res['archive']} ({res['files']} files)")
        if res.get("safety"):
            print(f"Safety backup: {res['safety']}")
        return 0
    if args.service and not _is_windows() and not background._in_gnos_systemd_service() and not os.environ.get("GNOS_SERVICE_DIRECT"):
        from . import service
        return service.cli_start_service(raw_args)
    background.maybe_detach_from_terminal(raw_args, args=args)
    if not (args.init_config or args.print_config or args.web_passwd):
        # Probebetrieb nach einem Update: Startversuche zaehlen, bei
        # wiederholtem Absturz auf die alte Version zurueck.
        from .updater import guard
        guard.on_start(raw_args)

    if args.init_config:
        path = Path(args.init_config).expanduser()
        if path.exists():
            print(f"File exists already, not overwritten: {path}",
                  file=sys.stderr)
            return 1
        cfg = Config(None)
        cfg._load_defaults()  # immer die eingebauten Defaults schreiben
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(cfg.sample_ini(), encoding="utf-8")
        print(f"Sample configuration written: {path}")
        return 0

    cfg = Config(args.config)
    apply_overrides(cfg, args)

    if args.print_config:
        print(cfg.describe())
        return 0

    if args.web_passwd:
        return set_web_password(cfg)

    from contextlib import ExitStack
    with ExitStack() as data_locks:
        try:
            held_paths = acquire_data_locks(cfg, data_locks)
        except StartCheckError as exc:
            print(f"gnos-ng: start aborted: {exc}", file=sys.stderr)
            return 2
        return _run(args, raw_args, cfg, background, data_locks, held_paths)


def _run(args, raw_args, cfg, background, data_locks, held_paths) -> int:
    logger = setup_logging(
        cfg.log_path, getattr(logging, args.log_level), console=args.headless,
        max_bytes=cfg.getint("paths", "log_max_bytes", 1000000),
        backups=cfg.getint("paths", "log_backups", 5),
    )
    logger.info("gnos-ng %s starting: %s", __version__, cfg.local_call)

    # Funkgeraete-Profile: Probebetrieb VOR dem Oeffnen der Ports auswerten
    # (bei Rueckfall wird gnos.ini bereits hier zurueckgesetzt), danach die
    # Konfiguration frisch laden und das erste Profil aus dem Ist-Zustand
    # anlegen.  Beides veraendert ausser radios.json keine Datei.
    from . import radios
    try:
        startup_msg = radios.on_startup(cfg.path)
    except Exception:
        logger.exception("radio profile startup check failed")
        startup_msg = None
    if startup_msg:
        logger.warning(startup_msg)
        cfg = Config(args.config)
        apply_overrides(cfg, args)
        try:
            acquire_data_locks(cfg, data_locks, held_paths)
        except StartCheckError as exc:
            logger.error("start aborted after radio profile recovery: %s", exc)
            return 2
    try:
        radios.ensure_initial_profile(cfg)
    except Exception:
        logger.exception("could not create the initial radio profile")

    app = GnosApp(cfg, logger)

    hard_exit_timers: list = []
    handling_signal = False

    def _hard_exit_later(code: int, delay: float = 5.0) -> None:
        """Notbremse: endet der Prozess nach dem Stopp nicht von selbst
        (z. B. haengt der Eingabe-Thread von Textual an einem verlorenen
        Terminal), wird er nach ``delay`` Sekunden hart beendet.  Live
        28.11. (Pi): nach SIGTERM blieb gnos mit 100 % CPU stehen."""
        if getattr(app, "update_plan", None):
            return          # Neustart fuer ein Update: Ablauf nicht abschiessen
        timer = threading.Timer(delay, os._exit, args=(code,))
        timer.daemon = True
        timer.start()
        hard_exit_timers.append(timer)

    def _cleanup(signum, frame):
        nonlocal handling_signal
        if handling_signal or app.quit_requested:
            return
        handling_signal = True
        gate = getattr(app, "_transmit_gate", None)
        if gate is not None and not getattr(app, "_stopped", False):
            from .txguard import tx_blockers
            with gate.lock:
                gate.closed = True
            while not app.quit_requested and tx_blockers(app):
                time.sleep(0.1)
        if app.quit_requested:
            return
        # Erst nach dem Ende der Sendung darf der Fallback greifen.
        try:
            app.stop()
        except Exception:
            pass
        _hard_exit_later(128 + signum, 2.0 if _terminal_lost() else 5.0)
        raise SystemExit(128 + signum)

    tty_name = _controlling_tty()

    def _terminal_lost() -> bool:
        return bool(tty_name) and not os.path.exists(tty_name)

    def _watch_terminal() -> None:
        # Linux: verschwindet das Terminal (tmux/SSH weg) ohne SIGHUP, sieht
        # die Oberflaeche nur noch Dateiende auf stdin und dreht leer.  Dann
        # geordnet beenden statt weiterzulaufen.
        while True:
            time.sleep(5.0)
            if _terminal_lost():
                logger.warning("terminal %s is gone - stopping gnos", tty_name)
                os.kill(os.getpid(), signal.SIGHUP)
                return

    daemon_mode = (
        (args.background and not args.terminal)
        or (args.service and not args.terminal and not (os.environ.get("TMUX") and tty_name))
    )

    if tty_name and not args.headless and not daemon_mode:
        threading.Thread(target=_watch_terminal, name="tty-watch",
                         daemon=True).start()

    for _name in ("SIGTERM", "SIGHUP", "SIGINT"):
        _sig = getattr(signal, _name, None)
        if _sig is None:
            continue        # z. B. SIGHUP existiert unter Windows nicht
        try:
            signal.signal(_sig, _cleanup)
        except (ValueError, OSError):
            pass

    try:
        if args.headless:
            app._ui_kind = "headless"
            HeadlessUI(app).run()
        elif daemon_mode:
            app._ui_kind = "background"
            app.start()
            if app.web is None or not app.web.running:
                print("gnos-ng: web interface failed to start in background mode",
                      file=sys.stderr)
                logger.error("web interface failed to start in background mode")
                app.stop()
                return 2
            if not args.service:
                from .updater import paths as upd_paths
                threading.Thread(
                    target=background.refresh_desktop_when_ready,
                    args=(upd_paths.launch_path(), app._stop),
                    name="desktop-refresh",
                    daemon=True,
                ).start()
            while app.running and not app._stop.wait(1.0):
                pass
        else:
            mode = (args.ui or os.environ.get("GNOS_UI", "auto")).lower()
            app.start()
            if mode in ("textual", "auto"):
                try:
                    from .ui_textual import TextualUI
                except ImportError:
                    if mode == "textual":
                        print("Textual is not installed. Please:\n"
                              "  python3 -m pip install 'textual>=0.60'\n"
                              "or use the curses UI with --ui curses.",
                              file=sys.stderr)
                        return 1
                    from .ui import UI
                    UI(app, color=not args.no_color).run()
                else:
                    TextualUI(app, color=not args.no_color).run()
            else:
                from .ui import UI
                UI(app, color=not args.no_color).run()
    except StartCheckError as exc:
        print(f"gnos-ng: start aborted: {exc}", file=sys.stderr)
        logger.error("start aborted: %s", exc)
        app.stop()
        return 2
    except Exception:
        logger.exception("Fatal error")
        app.stop()
        return 1
    finally:
        app.stop()
        if app.quit_requested:
            app.web_quit_done.wait()
            return app.web_quit_exit_status
        plan = getattr(app, "update_plan", None)
        if getattr(app, "_shutdown_incomplete", False):
            logger.error("shutdown incomplete; update and in-process restart deferred")
            return 1
        restore_plan = getattr(app, "restore_plan", None)
        if restore_plan:
            from . import userbackup
            for timer in hard_exit_timers:
                timer.cancel()
            ok = userbackup.run_restore_after_stop(restore_plan, cfg.path, logger)
            for h in list(logging.getLogger().handlers):
                try:
                    h.flush()
                except Exception:
                    pass
            sys.stdout.flush()
            sys.stderr.flush()
            if not ok:
                return 1
            if _is_windows():
                if restore_plan.get("auto_restart"):
                    return 75
                return 0
            os.environ["GNOS_NO_BROWSER"] = "1"
            os.execv(sys.executable, [sys.executable, "-m", "gnos_ng"] + list(raw_args))
        if plan:
            # Selbst-Update: gnos ist vollstaendig beendet (Oberflaeche,
            # Weboberflaeche, Funk); jetzt umschalten und neu starten.
            app._update_exiting = True
            for timer in hard_exit_timers:
                timer.cancel()
            from .updater import apply as update_apply
            code = update_apply.run_restart(plan, raw_args, logger)
            logging.shutdown()
            os._exit(code)
        if getattr(app, "restart_requested", False) and _is_windows() and os.environ.get("GNOS_LAUNCHER"):
            # Windows-Launcher (gnos-ng.exe): Exit-Code 75 loest Neustart aus
            for timer in hard_exit_timers:
                timer.cancel()
            for h in list(logging.getLogger().handlers):
                try:
                    h.flush()
                except Exception:
                    pass
            sys.stdout.flush()
            sys.stderr.flush()
            return 75
        if getattr(app, "restart_requested", False) and not _is_windows():
            # Neustart nach 'Station einrichten' (Weboberflaeche)
            app._setup_exiting = True
            for timer in hard_exit_timers:
                timer.cancel()
            for h in list(logging.getLogger().handlers):
                try:
                    h.flush()
                except Exception:
                    pass
            sys.stdout.flush()
            sys.stderr.flush()
            os.environ["GNOS_NO_BROWSER"] = "1"
            os.execv(sys.executable, [sys.executable, "-m", "gnos_ng"] + list(raw_args))
        # Haengt ein Nicht-Daemon-Thread (Textual-Eingabe am verlorenen
        # Terminal), endet der Interpreter sonst nie.
        main_thread = threading.main_thread()
        if any(t is not main_thread and not t.daemon and t.is_alive()
               for t in threading.enumerate()):
            _hard_exit_later(129 if _terminal_lost() else 0)
    return 0


def _is_windows() -> bool:
    return os.name == "nt"


def _controlling_tty() -> str:
    """Pfad des Terminals auf stdin (Linux/macOS), sonst ""."""
    if os.name == "nt":
        return ""
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return ""
        return os.ttyname(sys.stdin.fileno())
    except (OSError, ValueError, AttributeError):
        return ""


if __name__ == "__main__":
    raise SystemExit(main())

"""Anbindung der Weboberflaeche an ``GnosApp``.

- Start/Stopp mit gnos, Befehle ``web``, ``web on|off``, ``web passwd``
- ``web_command``: eine Befehlszeile aus dem Browser ueber denselben Parser
  wie an der Konsole; die Ausgabe landet in einem eigenen, unsichtbaren
  Fenster (``_local.web_win``) und nicht im aktiven Fenster des Bedieners.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

import threading
import webbrowser
from typing import Optional

from ..platform_support import open_url_detached
from . import auth, firewall
from . import state as webstate

# Befehle, die im Browser (noch) nicht gehen: beenden gnos oder brauchen die
# Konsole (verdeckte Eingabe).
_WEB_BLOCKED = {"quit", "exit"}
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::")


def _consume_no_browser() -> bool:
    """Liest GNOS_NO_BROWSER und entfernt die Variable aus os.environ."""
    val = os.environ.pop("GNOS_NO_BROWSER", "").strip().lower()
    return bool(val) and val not in ("0", "false", "no", "off")


def _consume_open_browser() -> bool:
    """Liest GNOS_OPEN_BROWSER und entfernt die Variable aus os.environ."""
    val = os.environ.pop("GNOS_OPEN_BROWSER", "").strip().lower()
    return bool(val) and val not in ("0", "false", "no", "off")


class WebMixin:
    web = None                     # WebServer, wenn er laeuft
    _web_pw: Optional[dict] = None  # offene Passwortabfrage (Konsole)
    _web_mg_lock = threading.Lock()

    # -- Start/Stopp -------------------------------------------------------
    def _web_wanted(self) -> bool:
        override = getattr(self.cfg, "web_override", None)
        if override is not None:
            return bool(override)
        return self.cfg.getbool("web", "enabled", False)

    def _web_start(self, announce: bool = True) -> bool:
        from .server import WebServer
        if self.web is not None and self.web.running:
            return True
        server = WebServer(self, self.cfg, self.log)
        why = server.start()
        if why:
            self.system(f"Web: {why}", "warn")
            return False
        self.web = server
        if server.https and not server._local_bind():
            threading.Thread(target=firewall.ensure_lan_firewall, args=(server.port, self.log),
                             name="web-lan-firewall", daemon=True).start()
        # Nach einem Neustart aus der Weboberflaeche die Browser-Sitzungen
        # uebernehmen, damit niemand sich neu anmelden muss
        try:
            n = self._web_load_sessions(self._web_restart_sessions_path())
            if n:
                self.log.info("web: %d session(s) kept over the restart", n)
        except Exception:
            self.log.exception("web: restoring sessions failed")
        if announce:
            self.system(f"Web interface on {server.url}", "ok")
        if server.host in ("0.0.0.0", "::"):
            self.system(f"Web: listening on all interfaces ({server.host}:{server.port}) - "
                        f"reachable from the LAN; for remote access use a VPN, "
                        f"no port forwarding.", "info")
        want_open = self.cfg.getbool("web", "open_browser", False)
        force_open = _consume_open_browser()
        no_browser = _consume_no_browser()
        if (want_open or force_open) and server.host in _LOCAL_HOSTS and not no_browser:
            threading.Thread(target=self._web_open_browser, args=(server.local_url,),
                             name="web-browser", daemon=True).start()
        return True

    def _web_open_browser(self, url: str) -> None:
        if _consume_no_browser():
            self.log.info("web: GNOS_NO_BROWSER set, skipping browser")
            return
        if webstate._runs_as_gnos_service():
            self.log.info("web: running as service, skipping browser")
            return
        if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            self.log.info("web: no DISPLAY/WAYLAND_DISPLAY, skipping browser")
            return
        try:
            if not open_url_detached(url):
                self.log.info("web: browser not opened")
        except Exception as exc:
            self.log.info("web: browser not opened: %s", exc)

    def _web_stop(self) -> bool:
        server, self.web = self.web, None
        return server is None or server.stop()

    def _web_restart_sessions_path(self):
        """Datei fuer Sitzungen ueber einen Neustart aus der Weboberflaeche."""
        return Path(self.cfg.path).parent / "web-restart-sessions.json"

    def _web_save_sessions(self, path) -> bool:
        """Speichert laufende Browser-Sitzungen atomar (Rechte 600) fuer einen Neustart."""
        if self.web is None:
            return False
        p = Path(path)
        tmp = p.with_name(f".{p.name}.tmp.{os.getpid()}")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            payload = {"time": time.time(), "items": self.web.sessions.export_items()}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, p)
            return True
        except Exception:
            if getattr(self, "log", None) is not None:
                self.log.exception("web: saving sessions failed")
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return False

    def _web_load_sessions(self, path, max_age_s: float = 900) -> int:
        """Laedt gesicherte Sitzungen (max. max_age_s alt) und loescht die Datei immer."""
        p = Path(path)
        if not p.exists():
            return 0
        try:
            raw = p.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                return 0
            saved_at = data.get("time")
            if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
                return 0
            if time.time() - float(saved_at) > max_age_s:
                return 0
            if self.web is None:
                return 0
            return self.web.sessions.import_items(data.get("items") or [], max_age_s=max_age_s)
        except Exception:
            if getattr(self, "log", None) is not None:
                self.log.exception("web: loading sessions failed")
            return 0
        finally:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def web_status_text(self) -> str:
        if self.web is not None and self.web.running:
            n = len(self.web.sessions.active())
            return f"on, {self.web.url} ({n} session{'s' if n != 1 else ''})"
        return "off" if not self._web_wanted() else "off (" + self.cfg.web_summary() + ")"

    # -- Befehl web ---------------------------------------------------------
    def cmd_web(self, args: list) -> None:
        sub = (args[0].lower() if args else "")
        if sub in ("", "status"):
            self.system(f"Web: {self.web_status_text()}", "info")
            if self.web is not None and self.web.running:
                for sess in self.web.sessions.active():
                    self.system(f"  session from {sess.ip}", "info")
            if auth.uses_default(self.cfg.get("web", "password_hash", "")):
                self.system("Web: default password 'admin' in use - 'web passwd' sets your own.",
                            "info")
            return
        if sub == "on":
            if self._web_start():
                return
            return
        if sub == "off":
            if self.web is None:
                self.system("Web interface is off.", "info")
                return
            self._web_stop()
            self.system("Web interface stopped.", "ok")
            return
        if sub in ("passwd", "password"):
            if getattr(self._local, "web_win", None) is not None:
                self.system("web passwd only at the console (hidden input).", "warn")
                return
            self._web_pw = {"stage": 1, "first": "", "win": self.win}
            self.system("Set the web password (at least 8 characters and 2 special characters, "
                        "input hidden; Ctrl-C cancels).", "info")
            return
        self.system("Usage: web | web on | web off | web passwd", "warn")

    # -- verdeckte Passworteingabe an der Konsole --------------------------
    def web_pw_active(self) -> bool:
        pw = self._web_pw
        return pw is not None and pw.get("win") is self.win

    def input_masked(self) -> bool:
        """Eingabezeile verdeckt anzeigen (curses/Textual)."""
        return self.web_pw_active() or self.bbs_pw_active()

    def web_pw_prompt(self) -> str:
        return "Web password> " if (self._web_pw or {}).get("stage") == 1 \
            else "Repeat password> "

    def web_pw_cancel(self) -> bool:
        if self._web_pw is None:
            return False
        self._web_pw = None
        self.system("Web password unchanged.", "warn")
        return True

    def web_pw_input(self, line: str) -> None:
        pw = self._web_pw
        if pw is None:
            return
        if pw["stage"] == 1:
            why = auth.web_password_problem(line)
            if why:
                self._web_pw = None
                self.system(f"Web password not set: {why}.", "warn")
                return
            pw["first"], pw["stage"] = line, 2
            return
        first = pw["first"]
        self._web_pw = None
        if line != first:
            self.system("Web password not set: the two entries differ.", "warn")
            return
        self.web_set_password(first)

    def web_set_password(self, password: str) -> bool:
        try:
            with self.cfg.transaction():
                self.cfg.set("web", "password_hash", auth.hash_password(password))
                self.cfg.set("web", "password_change_required", "no")
                self.cfg.save()
        except OSError as exc:
            self.system(f"Web password could not be saved: {exc}", "err")
            return False
        self.log.info("web: password changed")
        if self.web is not None:
            self.web.sessions.clear()          # alle neu anmelden
        self.system("Web password saved." + ("" if self.web is not None else
                    " Start the web interface with 'web on'."), "ok")
        return True

    # -- Befehl aus dem Browser --------------------------------------------
    def _keep_origin_window(self, fn):
        """Arbeits-Thread (Ping, Anruf nach DCD) meldet sich im Fenster, aus
        dem der Browser-Befehl kam, nicht im aktiven Fenster der Konsole."""
        origin = getattr(self._local, "web_win", None)
        if origin is None or origin not in self.windows:
            return fn

        def run(*args, **kwargs):
            self._local.web_win = origin
            try:
                return fn(*args, **kwargs)
            finally:
                self._local.web_win = None
        return run

    @staticmethod
    def _web_blocked(text: str) -> str:
        """Fehlermeldung, wenn die Zeile im Browser nicht erlaubt ist."""
        words = text.lstrip(":/").split()
        if not words:
            return ""
        word = words[0].lower()
        if word in _WEB_BLOCKED or (word == "web" and words[1:2] and
                                    words[1].lower() in ("passwd", "password")):
            return f"'{text}' is not available in the web interface."
        return ""

    def _web_run(self, win, fn):
        """``fn`` als Bedieneingabe im Fenster ``win`` (eine Eingabe zur Zeit)."""
        with self._input_lock:
            prev = getattr(self._local, "web_win", None)
            self._local.web_win = win
            try:
                return fn()
            finally:
                self._local.web_win = prev

    @staticmethod
    def _new_lines(win, before: list) -> list:
        after = win.snapshot_lines()
        if len(after) >= len(before) and after[:len(before)] == before:
            new = after[len(before):]
        else:
            new = after                       # Fenster wurde geleert
        return [(t, g) for t, g in new if t.strip()]

    def web_command(self, line: str) -> list:
        """Befehlszeile wie an der Konsole ausfuehren, Ausgabe zurueckgeben."""
        from ..app import Window
        text = _clean(line)
        if text.startswith(":"):
            text = text[1:].strip()
        if not text:
            return []
        why = self._web_blocked(text)
        if why:
            return [(why, "warn")]
        word = text.split()[0].lower()
        if word in ("c", "connect") and not self.simple_ui:
            # Anruf gehoert in ein Funkfenster (dort laufen die Meldungen)
            win = self._web_free_radio_window()
            if win is not None:
                return self.web_window_input(win.index, ":" + text)["lines"]
        out = Window(index=0, title="Web")

        def run():
            self.submit(":" + text)
            if self._dialog_window is out:
                # Dialog (Mail schreiben, Postfach) gehoert in ein Fenster
                self.cancel_mode()
                if self._dialog_window is out:
                    self._dialog_window = None
                out.add("*** This command opens a dialog - in the web interface "
                        "use the pages (e.g. Postfach, + Neue Nachricht).", "warn")
        self._web_run(out, run)
        return [(t, g) for t, g in out.snapshot_lines() if t.strip()]

    # -- Fenster (Funk-Chat, MeshCom) ------------------------------------------
    def web_window_kind(self, win) -> str:
        if win.transport == "mesh":
            return "mesh"
        if win.transport == "mesh_stream":
            return "mesh_live"
        if win.transport == "mesh_dm":
            return "mesh_dm"
        room = getattr(self, "_sysop_room", None)
        if room is not None and win is room[1].win:
            return "room"
        if (not self.simple_ui and self._is_radio_window(win)
                and not self._is_box_window(win) and win is not self.windows[2]):
            return "radio"
        return ""

    def web_find_window(self, index):
        try:
            index = int(index)
        except (TypeError, ValueError):
            return None
        win = next((w for w in list(self.windows) if w.index == index), None)
        if win is None or not self.web_window_kind(win):
            return None
        if self.simple_ui and win not in self.visible_windows():
            return None
        return win

    def _web_free_radio_window(self):
        radio = [w for w in list(self.windows) if self.web_window_kind(w) == "radio"]
        busy = ("connected", "calling", "incoming")
        for win in radio:
            if not win.target and win.status not in busy:
                return win
        for win in radio:
            if win.status not in busy:
                return win
        return radio[0] if radio else None

    def web_window_meta(self, win) -> dict:
        kind = self.web_window_kind(win)
        dialog = (self._ui_mode in ("compose", "bbs") and self._dialog_window is win)
        data = {
            "index": win.index, "number": self.window_number(win),
            "title": win.display_title, "kind": kind,
            "target": win.target or "", "call": win.full_call or (win.target or ""),
            "status": win.status, "unread": win.unread, "seq": win.seq,
            "dialog": dialog,
            "dialog_kind": self._ui_mode if dialog else "",
        }
        if kind == "radio":
            data["port"] = self.window_port(win).name
            data["plain"] = self._web_plain_window(win)
            data["convers"] = self._web_is_convers(win, data)
            try:
                data["relay"] = self._relay_slot_for_window(win) is not None
            except Exception:
                data["relay"] = False
            typing_until = getattr(win, "typing_until", 0.0)
            typing = bool(win.status == "connected" and time.time() < typing_until)
            data["typing"] = typing
            data["typing_until"] = typing_until if typing else 0.0
        if kind == "room":
            data["convers"] = True
        if kind.startswith("mesh"):
            data["max_bytes"] = self._mesh_max_bytes()
        if kind == "mesh_live":
            data["stream_target"] = self._mesh_stream_target
            data["stream_on"] = bool(self._mesh_stream_enabled)
            data["readonly"] = not self.mesh_node_active()
            data["sync_server"] = self._meshsync_target() or ""
            pend = self._pending_mesh_send
            data["confirm"] = pend is not None
            data["confirm_target"] = pend[0] if pend else ""
            data["confirm_text"] = pend[1] if pend else ""
        if kind == "mesh_dm":
            data["dm_target"] = self._mesh_dm_target
            data["partners"] = list(self._mesh_dm_partners)
        return data

    def _web_plain_window(self, win) -> bool:
        """Verbindung zu einer Mailbox: Klartext statt Sprechblasen.
        Erkannt an der HELLO-Faehigkeit "mailbox" (ohne "room") oder an
        der Mailbox-Adresse des Servers (-10)."""
        if win.status not in ("connected", "calling", "incoming") or not win.target:
            return False
        try:
            session = self.window_session(win)
        except Exception:
            session = None
        caps = set(getattr(session, "peer_caps", None) or ())
        if "mailbox" in caps and "room" not in caps:
            return True
        call = (win.full_call or win.target or "").upper()
        box = (self._bcsync_target() or "").upper() if not self.simple_ui else ""
        if call and (call == box or self._is_box_call(call)):
            return True
        return False

    def _web_meshgroups(self):
        mg = getattr(self, "_web_meshgroups_inst", None)
        if mg is None:
            with self._web_mg_lock:
                mg = getattr(self, "_web_meshgroups_inst", None)
                if mg is None:
                    from .meshgroups import MeshGroups
                    mg = MeshGroups(self)
                    self._web_meshgroups_inst = mg
        return mg

    def web_windows(self) -> list:
        wins = [self.web_window_meta(w) for w in list(self.windows) if self.web_find_window(w.index)]
        wins.extend(self._web_meshgroups().metas())
        return wins

    # Zeilen, die das Programm selbst in ein Raumfenster schreibt (keine Raumtexte)
    _WEB_OWN_INFO = ("*** Connecting to ", "*** peer: ")

    def _web_is_convers(self, win, meta: dict) -> bool:
        """True, wenn das Fenster ein Convers-Raum ist (eigener Raum oder -11)."""
        if meta["kind"] == "room":
            return True
        try:
            session = self.window_session(win)
            if session and "room" in (session.peer_caps or ()):
                return True
        except Exception:
            pass
        # wie bei der Mailbox auch am Rufzeichen erkennen (Raum -11 des
        # Servers), falls das HELLO auf Funk verloren ging
        call = (win.full_call or win.target or "").upper()
        conv = webstate.connect_targets(self).get("connect_default", "")
        return bool(call and conv and call == conv.upper())

    def _web_chat_entry(self, win, meta: dict, entry) -> bool:
        """Filter fuer chat_only: Chattext ja, Statuszeilen des Programms nein.

        Convers-Raeume (eigener Raum oder Verbindung zu einem -11) legen ihre
        Zeilen als Textzeilen mit Tag rx/tx/info ab, nicht als Chat-Eintrag;
        die gehoeren zum Dialog und bleiben sichtbar."""
        # Ping-Antworten sind Bedienergebnisse und muessen trotz chat_only
        # sichtbar bleiben (insbesondere die Laufzeit mit Tag "ok").
        if entry.text.startswith("*** Ping "):
            return True
        if entry.kind in ("in", "out"):
            return True
        if entry.tag not in ("rx", "tx", "info"):
            return False
        if not self._web_is_convers(win, meta):
            return False
        return not (entry.tag == "info" and entry.text.startswith(self._WEB_OWN_INFO))

    def web_has_chat_news(self, win, meta: dict, prev):
        """Letzter im Browser sichtbare Eintrag (chat_only) und ob er neu ist.

        Funk-Chat und Raum zeigen keine Statuszeilen; eine neue Statuszeile
        allein soll im Menue keinen Hinweispunkt setzen (Betreiber 05.12.2026).
        Klartext-Verbindungen (Mailbox -10, ``plain``) sowie eigene gesendete
        Zeilen (``out``/``tx``) und als Klartext markierte Zeilen (``plain``)
        setzen ebenfalls keinen Hinweispunkt – nur echte eingehende
        Nachrichten von aussen."""
        if meta.get("kind") not in ("radio", "room"):
            return None, True
        if meta.get("plain"):
            return prev, False
        last = None
        for entry in reversed(win.snapshot_entries()):
            if getattr(entry, "plain", False):
                continue
            if not self._web_chat_entry(win, meta, entry):
                continue
            if entry.kind == "out" or entry.tag == "tx":
                continue
            last = entry
            break
        return last, (last is not None and last is not prev)

    def web_window_view(self, win, limit: int = 300, chat_only: bool = False) -> dict:
        meta = self.web_window_meta(win)
        entries = win.snapshot_entries()
        if chat_only and meta["kind"] in ("radio", "room") and not meta.get("plain"):
            entries = [e for e in entries if self._web_chat_entry(win, meta, e)]
        entries = entries[-limit:]
        event = dict(win.event) if win.event else None
        return {
            "window": meta,
            "event": event,
            "entries": [{"kind": e.kind, "text": e.text, "tag": e.tag, "sender": e.sender,
                         "ts": e.ts, "status": e.status,
                         "plain": bool(getattr(e, "plain", False)),
                         "voice": getattr(e, "voice", None)} for e in entries],
        }

    def web_window_input(self, index, line: str) -> dict:
        """Eine Zeile so, als waere sie in diesem Fenster eingetippt."""
        win = self.web_find_window(index)
        if win is None:
            return {"ok": False, "error": "window", "lines": []}
        text = _clean(line)
        if not text.strip():
            return {"ok": True, "lines": []}
        room = self.web_window_kind(win) == "room" and text.lstrip()[:1] == "/"
        why = "" if room else self._web_blocked(text) if text.lstrip()[:1] in (":", "/") or \
            text.split()[0].lower() in _WEB_BLOCKED else ""
        if why:
            return {"ok": False, "error": "blocked", "lines": [(why, "warn")]}
        before = win.snapshot_lines()
        self._web_run(win, lambda: self.submit(text))
        win.unread = 0
        return {"ok": True, "lines": self._new_lines(win, before)}

    def web_window_cancel(self, index) -> dict:
        """Strg-C im Fenster: offenen Dialog (Mail, Postfach) abbrechen."""
        win = self.web_find_window(index)
        if win is None:
            return {"ok": False, "error": "window", "lines": []}
        before = win.snapshot_lines()

        def run():
            if self._dialog_window is win and self._ui_mode in ("compose", "bbs"):
                self.cancel_mode()
            elif win.transport == "mesh_stream" and self._pending_mesh_send is not None:
                self.submit("2")
        self._web_run(win, run)
        return {"ok": True, "lines": self._new_lines(win, before)}

    def web_window_seen(self, index) -> None:
        win = self.web_find_window(index)
        if win is not None:
            win.unread = 0

    def web_window_typing(self, index) -> dict:
        """Tippen im Web-Chat: kurzes Schreib-Signal an die Gegenstelle."""
        win = self.web_find_window(index)
        if win is None:
            return {"ok": False, "error": "window", "lines": []}
        return {"ok": True, "sent": bool(self.notify_local_typing(win))}

    def web_connect(self, call: str, port: str = "", via: str = "",
                    relay: bool = False) -> dict:
        """Funkverbindung aus dem Browser: ``c [port:]CALL [via DIGI[,DIGI]]``
        bzw. ``c relay [port:]CALL`` in einem freien Funkfenster."""
        if self.simple_ui:
            return {"ok": False, "error": "profile", "window": None,
                    "lines": [("'c' does not exist in the MeshCom client.", "warn")]}
        call = _clean(call).upper()
        port = _clean(port)
        if not call or " " in call or (port and (port not in self.ports or " " in port)):
            return {"ok": False, "error": "call", "window": None,
                    "lines": [("Invalid callsign or port.", "warn")]}
        try:
            from ..ax25 import parse_call
            parse_call(call)
        except ValueError as exc:
            return {"ok": False, "error": "call", "window": None,
                    "lines": [(f"Invalid callsign: {exc}", "warn")]}
        reserved = {7, 10, 11}
        if "-" in call:
            ssid = int(call.rpartition("-")[2])
            # Der Convers-Button verbindet gezielt mit der Raum-SSID des
            # konfigurierten Servers. Andere Dienst-SSIDs bleiben gesperrt.
            room_target = ""
            if ssid == 11:
                try:
                    base = self._bcsync_target().split("-")[0].upper()
                    room_target = f"{base}-11" if base else ""
                except Exception:
                    room_target = ""
            if ssid in reserved and call != room_target:
                return {"ok": False, "error": "call", "window": None,
                        "lines": [(f"SSID {ssid} is reserved and cannot be used for radio chat.", "warn")]}
        # Ohne SSID: Basisruf (SSID 0) rufen.  GNOS-Stationen nehmen den
        # Basisruf zusaetzlich als 1:1-Chat-Adresse an (chat_base_alias).
        # Digipeater: Komma oder Leerzeichen getrennt, Pruefung macht ``c``
        via_arg = ""
        if not relay:
            digis = [d for d in re.split(r"[\s,;]+", _clean(via).upper()) if d]
            if any(not re.fullmatch(r"[A-Z0-9]{1,6}(-[0-9]{1,2})?", d) for d in digis):
                return {"ok": False, "error": "via", "window": None,
                        "lines": [("Invalid digipeater.", "warn")]}
            via_arg = f" via {','.join(digis)}" if digis else ""
        win = next((w for w in list(self.windows) if self.web_window_kind(w) == "radio"
                    and (w.target or "").upper() == call
                    and w.status in ("connected", "calling", "incoming")), None)
        if win is not None:
            return {"ok": True, "window": win.index,
                    "lines": [(f"{call} is already open in window {self.window_number(win)}.", "info")]}
        win = self._web_free_radio_window()
        if win is None:
            return {"ok": False, "error": "window", "window": None, "lines": []}
        prefix = "relay " if relay else ""
        res = self.web_window_input(win.index, f":c {prefix}{port + ':' if port else ''}{call}{via_arg}")
        target = next((w for w in list(self.windows) if self.web_window_kind(w) == "radio"
                       and (w.target or "").upper() == call), win)
        res["window"] = target.index
        return res

    # -- Mail ------------------------------------------------------------------
    def web_send_mail(self, to: str, subject: str, body: str,
                      reply_to: Optional[int] = None) -> dict:
        """Mail wie mit ``m`` geschrieben: gleicher Abschluss (finish_mail)."""
        from ..app import ComposeState, Window
        from ..mailgw.mixin import INTERNET_HINT_EN
        out = Window(index=0, title="Web")
        to = _clean(to).upper()
        subject = _clean(subject)[:200]
        lines = [_clean(l, keep_space=True) for l in (body or "").replace("\r\n", "\n").split("\n")]
        while lines and not lines[-1].strip():
            lines.pop()
        result = {"ok": False, "id": None, "local": False}

        def run():
            from ..mailbox_box.fbbfwd import parse_bbs_address
            if self._dialog_blocks_new():
                return
            if "@" in to and parse_bbs_address(to) is None:
                out.add(INTERNET_HINT_EN, "warn")
                return
            err = self._mail_call_error(to) if to else "the recipient must not be empty"
            if err:
                out.add(f"Invalid callsign: {err}", "warn")
                return
            if reply_to is not None:
                orig = self.store.get(reply_to)
                if orig is None or orig.direction != "in":
                    out.add("The mail to answer no longer exists.", "warn")
                    return
            last = self.store.list_outbox(limit=1)
            last_id = last[0].id if last else 0
            port = self.window_port(out)
            self._local.in_submit = True
            try:
                with self.port_context(port, self._window_slot(out)):
                    self.compose = ComposeState(stage="body", to_call=to,
                                                subject=subject or "(no subject)",
                                                body=lines, reply_to=reply_to,
                                                return_mode=self._dialog_origin())
                    self.mode = "compose"
                    self.finish_mail()
            finally:
                self._local.in_submit = False
                if self._dialog_window is out:
                    self._dialog_window = None
            m = self.store.list_outbox(limit=1)
            if m and m[0].id > last_id:
                result["ok"], result["id"] = True, m[0].id
                result["local"] = (m[0].state == "sent"
                                   and self._is_local_mail_target(m[0].to_call))
        self._web_run(out, run)
        result["lines"] = [(t, g) for t, g in out.snapshot_lines() if t.strip()]
        return result

    _INBOUND_INTERNET_BODY_RE = re.compile(r"^Internet-Mail von\s+([^\s<>]+)\s*$", re.IGNORECASE)
    _CALLSIGN_LOCALPART_RE = re.compile(r"^([A-Za-z0-9]{3,7})(?:-([0-9]{1,2}))?$")

    def _mesh_reply_reachable(self, call_upper: str, base: str) -> str:
        """Prueft, ob ein Rufzeichen ueber MeshCom (Stream oder Presence) erreichbar ist."""
        cfg = getattr(self, "cfg", None)
        heard_win = cfg.getint("meshcom", "mail_heard_window", 600) if cfg else 600
        pres_age = cfg.getint("meshcom", "presence_max_age", 3600) if cfg else 3600
        targets = (call_upper, base) if call_upper != base else (base,)
        stream = getattr(self, "mesh_stream", None)
        if stream is not None:
            for target in targets:
                hit = stream.last_heard(target, heard_win)
                if hit is not None:
                    return str(hit[0]).upper()
        pres = getattr(self, "mesh_presence", None)
        if pres is not None:
            for target in targets:
                hit = pres.last_seen(target, pres_age)
                if hit is not None:
                    return str(hit[0]).upper()
        return ""

    def _external_internet_reply(self, msg) -> Optional[dict]:
        """Bei extern eingegangener Internet-Mail Ziel und Betreff ermitteln."""
        from ..mail_attachment import unpack
        from ..mailgw.address import FORWARD_RE, is_valid_address
        m = FORWARD_RE.match(msg.subject or "")
        if not m:
            return None
        addr = m.group(2).strip()
        if not is_valid_address(addr):
            return None
        body_text, _ = unpack(msg.body or "")
        first_line = next((ln.strip() for ln in body_text.splitlines() if ln.strip()), "")
        bm = self._INBOUND_INTERNET_BODY_RE.match(first_line)
        if not bm or bm.group(1).strip().lower() != addr.lower():
            return None
        orig_subject = (m.group(3) or "").strip() or "(kein Betreff)"
        reply_subject = (
            orig_subject if re.match(r"^(?:re|aw)\s*:", orig_subject, re.I)
            else f"Re: {orig_subject}"
        )
        localpart = addr.partition("@")[0].strip()
        cm = self._CALLSIGN_LOCALPART_RE.match(localpart)
        if cm:
            base = cm.group(1).upper()
            ssid = int(cm.group(2)) if cm.group(2) is not None else None
            is_call = (
                bool(re.search(r"[A-Z]", base) and re.search(r"\d", base))
                and (ssid is None or 0 <= ssid <= 99)
            )
            if is_call and base not in self._own_bases():
                call_upper = f"{base}-{ssid}" if ssid is not None else base
                if not getattr(self, "simple_ui", False) and getattr(self, "mheard", None) is not None:
                    mh = self.mheard.get(call_upper)
                    if mh is not None and mh.station:
                        return {"to": mh.station.upper(), "subject": reply_subject, "reply_to": msg.id}
                mesh_call = self._mesh_reply_reachable(call_upper, base)
                if mesh_call:
                    return {"to": mesh_call, "subject": reply_subject, "reply_to": msg.id}
        if webstate.internet_available(self):
            return {"kind": "internet", "to": addr, "subject": reply_subject, "reply_to": msg.id}
        return None

    def web_reply_target(self, msg_id: int) -> dict:
        msg = self.store.get(msg_id)
        if msg is None or msg.direction != "in":
            return {}
        internet_reply = self._external_internet_reply(msg)
        if internet_reply is not None:
            return internet_reply
        subject = msg.subject if msg.subject.lower().startswith("re:") else f"Re: {msg.subject}"
        return {"to": self.reply_target(msg), "subject": subject, "reply_to": msg.id}

    def web_forward_target(self, msg_id: int) -> dict:
        """Vorlage fuer eine Weiterleitung: Betreff und Text der Mail.

        Der Anhang wird nicht in den Text kopiert, sondern als Base64-Daten
        mitgegeben, damit der Verfassen-Dialog ihn unveraendert beilegen kann."""
        import base64
        from ..mail_attachment import unpack
        msg = self.store.get(msg_id)
        if msg is None:
            return {}
        body, attachment = unpack(msg.body or "")
        subject = (msg.subject or "").strip()
        if not re.match(r"^(?:fwd|wg)\s*:", subject, re.I):
            subject = f"Fwd: {subject}" if subject else "Fwd:"
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(msg.created))
        forwarded = "\n".join([
            "",
            "",
            "----- Weitergeleitete Nachricht -----",
            f"Von: {msg.from_call}",
            f"An: {msg.to_call}",
            f"Datum: {when}",
            f"Betreff: {msg.subject or '(kein Betreff)'}",
            "",
            body,
        ])
        data = {"subject": subject[:200], "body": forwarded}
        if attachment is not None:
            data["attachment"] = {
                "name": attachment["name"],
                "size": attachment["size"],
                "data": base64.b64encode(attachment["data"]).decode("ascii"),
            }
        return data


def _clean(text, keep_space: bool = False) -> str:
    """Eingabe aus dem Browser: eine Zeile, ohne Steuerzeichen."""
    text = str(text or "")
    text = "".join(ch for ch in text if ch == "\t" or ord(ch) >= 32 and ord(ch) != 127)
    text = text.replace("\t", " ")
    return text if keep_space else text.strip()

"""Startpruefung fuer gnos-ax25 (auftrag.md Abschnitt 8, Punkt 10).

Drei Gefahren, die eine Test- oder Zweitinstanz von der Produktion fernhalten
muessen:

1. ``[mercury] shutdown_process = yes`` mit einem ``shutdown_match``, das auf
   einen **fremden, laufenden** Prozess passt (und ``autostart = no``): Beim
   Beenden wuerde gnos diesen Prozess toeten.
2. Ein Listen-Port dieser Instanz (Telnet, MeshCom-UDP) ist bereits belegt.
3. Ein Datenpfad (Mailbox-DB, MHeard, Log, Empfangsordner) gehoert einer
   anderen **laufenden** gnos-Instanz.

Alles rein lokal und mit der Standardbibliothek.  Die Prozesssuche nutzt
``/proc`` und wird auf Systemen ohne ``/proc`` (z. B. Windows) uebersprungen.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from .config import DEFAULTS

LOCK_NAME = "gnos.lock"

# Datenpfade, die eine Instanz exklusiv fuer sich beansprucht.
_DATA_KEYS = (
    ("paths", "mailbox"),
    ("paths", "mheard"),
    ("paths", "log"),
    ("files", "receive_dir"),
)

_VAR_RE = re.compile(r"\$(\w+)|\$\{([^}]+)\}")


class StartCheckError(RuntimeError):
    """Start verweigert; die Meldung nennt den Grund im Klartext."""


# -- Prozesse -----------------------------------------------------------
def find_running_processes(pattern: str, proc_root: str = "/proc") -> list[tuple[int, str]]:
    """Prozesse, deren Kommandozeile ``pattern`` enthaelt (ohne eigene PID).

    Kapselt die Linux-Suche; ohne ``/proc`` (Windows) kommt eine leere Liste.
    """
    pattern = (pattern or "").strip()
    if not pattern or not os.path.isdir(proc_root):
        return []
    own = os.getpid()
    hits: list[tuple[int, str]] = []
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == own:
            continue
        try:
            raw = Path(proc_root, entry, "cmdline").read_bytes()
        except OSError:
            continue
        cmdline = " ".join(part.decode("utf-8", "replace")
                           for part in raw.split(b"\0") if part)
        if cmdline and pattern in cmdline:
            hits.append((pid, cmdline))
    return hits


def check_foreign_mercury(
    cfg,
    finder: Optional[Callable[[str], Iterable[tuple[int, str]]]] = None,
) -> None:
    """Fremden Mercury-Prozess erkennen, den gnos beim Stoppen toeten wuerde."""
    if not cfg.getbool("mercury", "shutdown_process", False):
        return
    if cfg.getbool("mercury", "autostart", False):
        # Wird das Modem von dieser Instanz gestartet, gehoert es zu ihr.
        return
    match = cfg.get("mercury", "shutdown_match", "").strip()
    if not match:
        return
    finder = finder or find_running_processes
    hits = list(finder(match))
    if not hits:
        return
    pid, cmdline = hits[0]
    more = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
    raise StartCheckError(
        f"shutdown_match '{match}' matches a running process (PID {pid}{more}: "
        f"{cmdline[:120]}), but this instance did not start it and "
        f"[mercury] autostart = no. Refusing to start: stopping gnos would "
        f"terminate that process."
    )


# -- Listen-Ports -------------------------------------------------------
def _port_in_use(host: str, port: int, udp: bool = False) -> bool:
    """Kurzer ``bind``-Test; 0 oder ungueltige Ports gelten als frei."""
    if port <= 0:
        return False
    family = socket.AF_INET6 if ":" in (host or "") else socket.AF_INET
    kind = socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
    sock = socket.socket(family, kind)
    try:
        if os.name == "nt":
            # Windows: SO_REUSEADDR liesse den bind auch bei einem aktiven
            # Listen gelingen (Review 27.11.); exklusiv binden.
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        elif not udp:
            # Kein TIME_WAIT-Fehler, aber ein aktives Listen wird erkannt.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host or "0.0.0.0", port))
        return False
    except OSError:
        return True
    finally:
        sock.close()


def check_listen_ports(cfg) -> None:
    """Telnet- und MeshCom-Port dieser Instanz muessen frei sein."""
    simple_ui = (cfg.get("ui", "profile", "advanced") or "").strip().lower() == "meshcom"
    if not simple_ui and cfg.getbool("telnet", "enabled", True):
        host = cfg.get("telnet", "host", "127.0.0.1") or "127.0.0.1"
        port = cfg.getint("telnet", "port", 2323)
        if _port_in_use(host, port):
            raise StartCheckError(
                f"telnet port {host}:{port} is already in use; another gnos "
                f"instance or a service is listening there."
            )
    if cfg.getbool("meshcom", "enabled", False):
        node_ip = (cfg.get("meshcom", "node_ip", "") or "").strip()
        node_call = (cfg.get("meshcom", "node_call", "") or "").strip()
        if not node_ip or not node_call:
            # Ohne Knoten startet die Schnittstelle nicht (nur Warnung).
            return
        host = cfg.get("meshcom", "bind", "0.0.0.0") or "0.0.0.0"
        port = cfg.getint("meshcom", "port", 1799)
        if _port_in_use(host, port, udp=True):
            raise StartCheckError(
                f"MeshCom UDP port {host}:{port} is already in use; another "
                f"gnos instance or a MeshCom client is bound to it."
            )


# -- Datenpfade / Instanz-Lock -----------------------------------------
def instance_paths(cfg) -> list[Path]:
    """Die von ``Config`` gelieferten Datenpfade dieser Instanz."""
    values = [
        cfg.get("paths", "mailbox", ""),
        cfg.get("paths", "mheard", ""),
        cfg.get("paths", "log", ""),
        cfg.get("files", "receive_dir", ""),
    ]
    paths: list[Path] = []
    for value in values:
        value = (value or "").strip()
        if not value:
            continue
        try:
            paths.append(Path(value).expanduser().resolve())
        except OSError:
            continue
    return paths


# -- Fremde gnos-Prozesse ----------------------------------------------
@dataclass
class ForeignInstance:
    """Eine andere laufende gnos-Instanz samt ihrer Datenpfade."""

    pid: int
    cmdline: str
    folder: Path
    paths: list[Path]


def _read_args(proc_root: str, entry: str) -> list[str]:
    try:
        raw = Path(proc_root, entry, "cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace")
            for part in raw.split(b"\0") if part]


def _read_cwd(proc_root: str, entry: str) -> Optional[Path]:
    try:
        return Path(os.readlink(Path(proc_root, entry, "cwd")))
    except OSError:
        return None


def _read_environ(proc_root: str, entry: str) -> dict[str, str]:
    try:
        raw = Path(proc_root, entry, "environ").read_bytes()
    except OSError:
        return {}
    env: dict[str, str] = {}
    for item in raw.split(b"\0"):
        if b"=" not in item:
            continue
        key, value = item.split(b"=", 1)
        env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


# Hilfsprogramme aus dem Paket, die keine laufende Station sind.  Der
# Desktop-Starter wartet waehrend des Starts auf die neue Station und darf
# sie nicht blockieren.
_HELPER_MODULES = ("gnos_ng.launch", "gnos_ng.background")


def _is_gnos_module(module: str) -> bool:
    if module in _HELPER_MODULES:
        return False
    return module == "gnos_ng" or module.startswith("gnos_ng.")


def _is_gnos_process(args: list[str]) -> bool:
    """Nur echte Python-/gnos-Starts, keine Editoren, grep oder tmux.

    Akzeptiert wird ``python* -m gnos_ng``, ``python* .../gnos_ng/__main__.py``
    und der native Launcher ``gnos-ng``.  ``grep gnos_ng`` oder
    ``vim gnos_ng/app.py`` fallen schon am Programmnamen heraus.
    """
    if not args:
        return False
    prog = os.path.basename(args[0]).lower()
    if prog.endswith(".exe"):
        prog = prog[:-4]
    if prog in ("gnos-ng", "gnos_ng"):
        return True
    if not prog.startswith("python"):
        return False
    for index, arg in enumerate(args[1:], start=1):
        if arg == "-m" and index + 1 < len(args):
            if _is_gnos_module(args[index + 1]):
                return True
        elif arg.startswith("-m") and not arg.startswith("--"):
            if _is_gnos_module(arg[2:]):
                return True
        normalised = arg.replace("\\", "/")
        if normalised.endswith("gnos_ng/__main__.py"):
            return True
    return False


def _config_argument(args: list[str]) -> Optional[str]:
    for index, arg in enumerate(args):
        if arg in ("--config", "-c"):
            return args[index + 1] if index + 1 < len(args) else None
        if arg.startswith("--config="):
            return arg.split("=", 1)[1]
        if arg.startswith("-c="):
            return arg.split("=", 1)[1]
        if arg.startswith("-c") and not arg.startswith("--"):
            return arg[2:]
    return None


def _expand_env(value: str, env: dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        return env.get(name, os.environ.get(name, match.group(0)))
    return _VAR_RE.sub(replace, value)


def _expand_foreign_path(value: str, cwd: Path,
                         env: dict[str, str]) -> Optional[Path]:
    value = (value or "").strip()
    if not value:
        return None
    value = _expand_env(value, env)
    home = env.get("HOME") or os.path.expanduser("~")
    if value == "~":
        value = home
    elif value.startswith("~/"):
        value = str(Path(home) / value[2:])
    path = Path(value)
    if not path.is_absolute():
        path = cwd / path
    try:
        return path.resolve()
    except OSError:
        return None


def _default_path_value(section: str, key: str) -> str:
    return DEFAULTS.get(section, {}).get(key, "")


def _foreign_paths(cp: configparser.ConfigParser, cwd: Path,
                   env: dict[str, str]) -> list[Path]:
    paths: list[Path] = []
    for section, key in _DATA_KEYS:
        if cp.has_option(section, key):
            value = cp.get(section, key)
        else:
            # Genau wie Config: fehlender Schluessel faellt auf DEFAULTS zurueck.
            value = _default_path_value(section, key)
        resolved = _expand_foreign_path(value, cwd, env)
        if resolved is not None:
            paths.append(resolved)
    return paths


def _foreign_instance(pid: int, args: list[str], cwd: Path,
                      env: dict[str, str]) -> ForeignInstance:
    config_arg = _config_argument(args)
    config_path = _expand_foreign_path(config_arg, cwd, env) if config_arg else None
    cp = configparser.ConfigParser(interpolation=None)
    if config_path is not None and config_path.is_file():
        try:
            cp.read(config_path, encoding="utf-8")
        except (OSError, configparser.Error):
            pass
    if config_path is not None:
        folder = config_path.parent
    else:
        # Ohne --config nutzt Config die eingebauten Standardpfade.
        default_mailbox = _expand_foreign_path(
            _default_path_value("paths", "mailbox"), cwd, env)
        folder = default_mailbox.parent if default_mailbox else cwd
    return ForeignInstance(
        pid=pid,
        cmdline=" ".join(args),
        folder=folder,
        paths=_foreign_paths(cp, cwd, env),
    )


def find_foreign_gnos_instances(
    proc_root: str = "/proc",
    alive: Optional[Callable[[int], bool]] = None,
) -> list[ForeignInstance]:
    """Andere laufende gnos-Prozesse mit Instanzordner und Datenpfaden.

    Rein lesend ueber ``/proc``; ohne ``/proc`` (z. B. Windows) leer.  Die
    eigene PID ist ausgenommen.  Fuer Tests darf ``proc_root`` ein
    kuenstliches Verzeichnis sein (``<pid>/cmdline``, ``<pid>/cwd``,
    optional ``<pid>/environ``).
    """
    if not os.path.isdir(proc_root):
        return []
    own_pid = os.getpid()
    found: list[ForeignInstance] = []
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == own_pid:
            continue
        if alive is not None and not alive(pid):
            continue
        args = _read_args(proc_root, entry)
        if not _is_gnos_process(args):
            continue
        cwd = _read_cwd(proc_root, entry)
        if cwd is None:
            continue
        env = _read_environ(proc_root, entry)
        found.append(_foreign_instance(pid, args, cwd, env))
    return found


def _is_within(path: Path, folder: Path) -> bool:
    try:
        return path.is_relative_to(folder)
    except AttributeError:                     # Python < 3.9
        try:
            path.relative_to(folder)
            return True
        except ValueError:
            return False


def _own_instance_folder(cfg) -> Optional[Path]:
    raw = getattr(cfg, "path", None)
    if not raw:
        return None
    try:
        return Path(raw).expanduser().resolve().parent
    except OSError:
        return None


def _folder_blocks(folder: Path, own_folder: Optional[Path]) -> bool:
    """Ein fremder Instanzordner, der unsere Pfade wirklich beansprucht.

    ``/``, das Home-Verzeichnis und Elternordner unseres eigenen
    Instanzordners sind zu weit gefasst (eine INI direkt im Home darf nicht
    alle Testinstanzen sperren).
    """
    try:
        folder = folder.resolve()
    except OSError:
        return False
    if folder == Path("/"):
        return False
    try:
        if folder == Path.home().resolve():
            return False
    except OSError:
        pass
    if own_folder is not None and own_folder != folder:
        try:
            if _is_within(own_folder, folder):
                return False
        except OSError:
            pass
    return True


def _conflict_message(path: Path, foreign: ForeignInstance,
                      extra: str = "") -> str:
    return (
        f"data path {path} belongs to another running gnos instance "
        f"(PID {foreign.pid}: {foreign.cmdline[:120]}){extra}. Use a separate "
        f"instance folder (mailbox, mheard, log, received)."
    )


def check_foreign_instances(
    cfg,
    proc_root: str = "/proc",
    alive: Optional[Callable[[int], bool]] = None,
) -> None:
    """Abbruch, wenn unsere Datenpfade einer anderen laufenden gnos gehoeren."""
    ours = instance_paths(cfg)
    if not ours:
        return
    own_folder = _own_instance_folder(cfg)
    for foreign in find_foreign_gnos_instances(proc_root, alive=alive):
        theirs = {str(path) for path in foreign.paths}
        shared = [path for path in ours if str(path) in theirs]
        if shared:
            raise StartCheckError(_conflict_message(shared[0], foreign))
        if _folder_blocks(foreign.folder, own_folder):
            inside = [path for path in ours if _is_within(path, foreign.folder)]
            if inside:
                raise StartCheckError(_conflict_message(
                    inside[0], foreign,
                    f" (instances folder {foreign.folder})"))


def lock_path(cfg) -> Path:
    """Instanz-Lock liegt im Datenverzeichnis (neben der Mailbox-DB)."""
    return cfg.mailbox_path.parent / LOCK_NAME


def acquire_exclusive(guard: Path) -> int:
    """Dateideskriptor mit nicht blockierendem OS-Lock oeffnen."""
    guard.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(guard, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def acquire_data_locks(cfg, stack, held=None) -> set[Path]:
    """Pro Datenpfad einen OS-Lock bis zum Schliessen des ExitStack halten."""
    held = set() if held is None else held
    requested = set(instance_paths(cfg)) | {lock_path(cfg).resolve()}
    for data_path in sorted(requested - held):
        guard = data_path.with_name("." + data_path.name + ".gnos-owner")
        try:
            fd = acquire_exclusive(guard)
        except OSError as exc:
            raise StartCheckError(f"cannot claim data path {data_path}: {exc}") from exc
        stack.callback(os.close, fd)
        held.add(data_path)
    marker = cfg.path.resolve().with_name("." + cfg.path.name + ".restore-incomplete")
    if marker.exists():
        raise StartCheckError(f"restore incomplete: check {marker} and recover files before removing it")
    return held


def _read_lock(path: Path) -> Optional[dict]:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
        if isinstance(data, int):
            return {"pid": data}
    except ValueError:
        # Aeltere/vereinfachte Form: nur eine PID.
        try:
            return {"pid": int(text)}
        except ValueError:
            return None
    return None


def _pid_alive_windows(pid: int) -> bool:
    """Windows: Prozess per ``OpenProcess`` pruefen.

    ``os.kill(pid, 0)`` ist unter Windows KEINE Lebendpruefung: 0 ist
    ``signal.CTRL_C_EVENT``; Python ruft ``GenerateConsoleCtrlEvent`` auf,
    das fuer eine normale PID scheitert (-> "tot", Sperre uebernommen) oder
    einer Konsolengruppe Strg+C schickt.  Live 26.11.: eine zweite Instanz
    mit demselben Datenpfad startete deshalb unter Windows ungehindert.
    """
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                     wintypes.DWORD]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False,
                                  pid)
    if not handle:
        # Zugriff verweigert heisst: der Prozess existiert.
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            return _pid_alive_windows(pid)
        except Exception:
            # Im Zweifel als lebend werten: lieber ein Start mit klarer
            # Meldung abgelehnt als zwei Instanzen auf denselben Daten.
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _alive_checker(proc_root: str) -> Callable[[int], bool]:
    """Lebend-Pruefung passend zur Prozessquelle.

    Fuer ein echtes ``/proc`` zaehlt ``kill(pid, 0)``.  Bei einem
    kuenstlichen ``proc_root`` (Tests) gilt ein PID als lebend, solange
    sein Ordner existiert.
    """
    try:
        if os.path.realpath(proc_root) == os.path.realpath("/proc"):
            return _pid_alive
    except OSError:
        pass
    root = Path(proc_root)

    def exists(pid: int) -> bool:
        return pid > 0 and (root / str(pid)).is_dir()

    return exists


def _lock_candidates(cfg) -> list[Path]:
    # Nur das eigene Datenverzeichnis: dort liegt der Lock dieser Instanz.
    return [lock_path(cfg)]


def _program_name_is_gnos(name: str) -> bool:
    """Deutet ein Programmname auf Python oder gnos?  Gross-/Klein-
    schreibung und ein ``.exe``-Suffix sind egal; leer heisst nein."""
    prog = (name or "").strip().lower()
    if prog.endswith(".exe"):
        prog = prog[:-4]
    return prog.startswith("python") or prog in ("gnos-ng", "gnos_ng")


def _windows_pid_program_name(pid: int) -> Optional[str]:
    """Windows: Programmname (``szExeFile``) zu ``pid``, sonst None.

    Nutzt die Toolhelp-Snapshot-API statt ``OpenProcess``: der normale
    Benutzer darf SYSTEM-Dienste wie ``SearchIndexer.exe`` nicht oeffnen,
    ihren Eintrag in der Prozessliste aber lesen.  argtypes/restype sind
    gesetzt (64 Bit), das Snapshot-Handle wird immer geschlossen.
    """
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),   # ULONG_PTR
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),      # MAX_PATH
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD,
                                                  wintypes.DWORD]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                         ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE,
                                        ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        return None
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return None
        while True:
            if entry.th32ProcessID == pid:
                return entry.szExeFile
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                return None
    finally:
        kernel32.CloseHandle(snapshot)


def _windows_pid_reused_by_other_program(
        pid: int,
        name_of: Optional[Callable[[int], Optional[str]]] = None,
) -> bool:
    """Windows: gehoert ``pid`` sicher KEINEM Python-/gnos-Prozess?

    ``name_of`` liefert den Programmnamen und ist fuer Tests injizierbar.
    Name nicht ermittelbar, leer oder Ausnahme -> False (Sperre bleibt
    wirksam).
    """
    name_of = name_of or _windows_pid_program_name
    try:
        name = name_of(pid)
    except Exception:
        return False
    if name is None:
        return False
    name = str(name).strip()
    if not name:
        return False
    return not _program_name_is_gnos(name)


def _pid_reused_by_other_program(
        pid: int,
        proc_root: str = "/proc",
        name_of: Optional[Callable[[int], Optional[str]]] = None,
) -> bool:
    """Gehoert ``pid`` sicher KEINEM Python-/gnos-Prozess?

    Linux prueft die Befehlszeile ueber ``/proc``, Windows den Programmnamen
    ueber die Toolhelp-Snapshot-API.  Nur bei eindeutig fremdem Programm
    True; im Zweifel (kein /proc, Python-Prozess, Name unbekannt) False -
    dann bleibt die Sperre wirksam.
    """
    if os.name == "nt":
        return _windows_pid_reused_by_other_program(pid, name_of=name_of)
    args = _read_args(proc_root, str(pid))
    if not args:
        return False
    return not _program_name_is_gnos(os.path.basename(args[0]))


def _check_lock_file(cfg, alive: Optional[Callable[[int], bool]] = None) -> None:
    alive = alive or _pid_alive
    ours = instance_paths(cfg)
    ours_by_name = {str(path): path for path in ours}
    own_pid = os.getpid()
    for path in _lock_candidates(cfg):
        data = _read_lock(path)
        if not data:
            continue
        try:
            pid = int(data.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0 or pid == own_pid or not alive(pid):
            # Veralteter Lock (tote PID) wird uebernommen.
            continue
        if _pid_reused_by_other_program(pid):
            # Nach Absturz/Stromausfall gehoert die PID einem fremden
            # Programm: Lock veraltet (Review 27.11.: der Dienst kam sonst
            # nach einem Neustart nie wieder hoch).
            continue
        if isinstance(data.get("paths"), list):
            # Immer alle tatsaechlichen Datenpfade vergleichen, auch
            # Standardpfade ohne ausdruecklichen INI-Eintrag.
            shared = [ours_by_name[str(p)] for p in data.get("paths") or []
                      if str(p) in ours_by_name]
        elif ours:
            # Nur eine PID, keine Pfade (sehr alter Lock): konservativ.
            shared = [ours[0]]
        else:
            shared = []
        if shared:
            raise StartCheckError(
                f"data path {shared[0]} belongs to another running gnos "
                f"instance (PID {pid}, lock {path}). Use a separate instance "
                f"folder (mailbox, mheard, log, received)."
            )


def check_instance_lock(cfg, proc_root: str = "/proc",
                        alive: Optional[Callable[[int], bool]] = None) -> None:
    """Abbruch, wenn ein Datenpfad einer anderen laufenden Instanz gehoert.

    Zwei Quellen: laufende gnos-Prozesse (auch das alte gnos-ng ohne Lock)
    und eine fremde ``gnos.lock`` im eigenen Datenverzeichnis.  ``proc_root``
    und ``alive`` sind fuer Tests injizierbar.
    """
    alive = alive or _alive_checker(proc_root)
    check_foreign_instances(cfg, proc_root=proc_root, alive=alive)
    _check_lock_file(cfg, alive=alive)


def write_instance_lock(cfg) -> None:
    """Eigene Lock-Datei mit PID und allen tatsaechlichen Datenpfaden."""
    path = lock_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "pid": os.getpid(),
        "paths": [str(p) for p in instance_paths(cfg)],
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    tmp = path.with_name(LOCK_NAME + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def remove_instance_lock(cfg) -> None:
    """Eigene Lock-Datei entfernen; fremde Locks bleiben liegen."""
    path = lock_path(cfg)
    data = _read_lock(path)
    if not data:
        return
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        return
    if pid != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


# -- Gesamtpruefung -----------------------------------------------------
def run_start_checks(
    cfg,
    uses_mercury: bool = True,
    finder: Optional[Callable[[str], Iterable[tuple[int, str]]]] = None,
    proc_root: str = "/proc",
    alive: Optional[Callable[[int], bool]] = None,
) -> None:
    """Alle Startpruefungen in fester Reihenfolge; wirft ``StartCheckError``."""
    if uses_mercury:
        check_foreign_mercury(cfg, finder=finder)
    check_listen_ports(cfg)
    check_instance_lock(cfg, proc_root=proc_root, alive=alive)

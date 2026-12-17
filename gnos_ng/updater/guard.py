"""Start-Schutz nach einem Update (ganz am Anfang von ``main``).

Startet die neue Version im Probebetrieb (``phase = trial``), zaehlt sie
die Startversuche.  Stuerzt sie wiederholt ab (z. B. Dienst mit
``Restart=always``), springt der Start-Schutz selbst zurueck und startet die
alte Version, auch wenn der Waechter nicht mehr laeuft.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import paths
from . import watchdog as wd

MAX_ATTEMPTS = 3


def on_start(args: list) -> None:
    """Vor allem anderen aufrufen.  Kehrt zurueck, wenn normal gestartet wird."""
    if os.environ.get("GNOS_UPDATE_DISABLE"):
        return
    try:
        state_file = paths.state_path()
        st = wd.read_state(state_file)
        if st.get("phase") in ("rolling_back", "rollback_failed"):
            raise SystemExit("gnos-ng: update recovery failed; inspect " + str(state_file))
        if st.get("phase") != "trial":
            return
        me = paths.install_root()
        is_win = st.get("platform") == "windows" or paths.platform_name() == "windows"
        try:
            if is_win:
                swap = st.get("win", {}).get("swap", {})
                is_new = bool(swap.get("done")) and me == Path(
                    swap.get("launch", st.get("launch", ""))).resolve()
            else:
                is_new = me == Path(st.get("new_dir", "")).resolve()
        except OSError:
            is_new = False
        if not is_new:
            return
        os.environ["GNOS_TRIAL_TX_HOLD"] = "1"
        attempts = int(st.get("attempts", 0)) + 1
        st = wd.update_state(state_file, attempts=attempts, pid=os.getpid(),
                             trial_tx_hold_pid=os.getpid())
        wd.log(state_file, f"guard: new version start attempt {attempts} pid={os.getpid()}")
        if attempts <= MAX_ATTEMPTS:
            _log_crashes(state_file)
            return
        if is_win:
            wd.update_state(state_file, guard_gave_up=True)
            wd.log(state_file,
                   f"guard: giving up after {attempts - 1} failed starts; watchdog will roll back")
            os._exit(3)
        if wd.rollback(state_file, f"new version failed to start {attempts - 1} times",
                       relaunch=False):
            st = wd.read_state(state_file)
            _start_old(st, args, state_file)
    except Exception as exc:            # der Start darf hieran nie scheitern
        try:
            wd.log(paths.state_path(), f"guard error: {exc!r}")
        except Exception:
            pass


def _log_crashes(state_file: Path) -> None:
    """Probebetrieb: einen Absturz beim Start (Traceback, der sonst nur im
    gleich geschlossenen Terminal stuende) fuer das Fehlerprotokoll sichern."""
    target = Path(state_file).with_name("start-error.log")
    previous = sys.excepthook

    def hook(etype, value, tb):
        try:
            import time
            import traceback
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"pid {os.getpid()}\n")
                fh.write("".join(traceback.format_exception(etype, value, tb)) + "\n")
        except Exception:
            pass
        previous(etype, value, tb)
    sys.excepthook = hook


def _start_old(st: dict, args: list, state_file: Path) -> None:
    os.environ.pop("GNOS_TRIAL_TX_HOLD", None)
    old_dir = Path(st.get("old_dir", ""))
    if paths.platform_name() == "windows":
        try:
            env = dict(os.environ, GNOS_NO_BROWSER="1")
            subprocess.Popen([str(old_dir / "gnos-ng.exe")], cwd=str(old_dir),
                             env=env,
                             creationflags=wd.CREATE_NEW_CONSOLE | wd.CREATE_BREAKAWAY_FROM_JOB,
                             startupinfo=wd.minimized_startupinfo(),
                             close_fds=True)
        except OSError as exc:
            wd.log(state_file, f"guard: cannot start old launcher: {exc}")
        os._exit(0)
    launch = Path(st.get("launch") or old_dir)
    wd.log(state_file, f"guard: exec old version in {launch}")
    os.chdir(str(launch))
    os.environ["GNOS_NO_BROWSER"] = "1"
    os.execv(sys.executable, [sys.executable, "-m", "gnos_ng"] + list(args))

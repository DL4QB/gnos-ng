"""Repariert die LAN-Freigabe nach Setup oder Selbst-Update."""

import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def _windows(port):
    helper = Path(__file__).resolve().parents[2] / "windows" / "web-firewall.ps1"
    if os.environ.get("GNOS_LAUNCHER") != "1" or not helper.is_file():
        return
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(helper), "-Port", str(port), "-PythonExe", sys.executable,
         "-OfferElevation"],
        capture_output=True, timeout=120, creationflags=0x08000000,
    )
    if result.returncode == 3:
        raise RuntimeError("administrator approval required for the GNOS HTTPS firewall rule")
    result.check_returncode()


def allow_ufw(port):
    ufw = shutil.which("ufw")
    if not ufw:
        return
    command = [ufw]
    if os.geteuid() != 0:
        command = ["sudo", "-n", ufw]
    status = subprocess.run(command + ["status"], capture_output=True, timeout=5,
                            env=dict(os.environ, LC_ALL="C"), check=True)
    if b"Status: active" not in status.stdout.splitlines():
        return
    addresses = json.loads(subprocess.check_output(
        ["ip", "-j", "address", "show", "up", "scope", "global"], timeout=5))
    networks = set()
    for interface in addresses:
        for address in interface["addr_info"]:
            ip = address.get("local")
            if ip and "prefixlen" in address:
                network = ipaddress.ip_network(f"{ip}/{address['prefixlen']}", strict=False)
                if network.prefixlen > 0 and network.num_addresses > 1:
                    networks.add(str(network))
    for network in sorted(networks):
        subprocess.run(command + ["allow", "from", network, "to", "any", "port", str(port),
                                  "proto", "tcp", "comment", f"gnos-ng Web TCP {port}"],
                       capture_output=True, timeout=5, check=True)


def ensure_lan_firewall(port, log):
    try:
        if os.name == "nt":
            _windows(port)
        elif sys.platform.startswith("linux") and not (Path(__file__).resolve().parents[2] / ".git").exists():
            allow_ufw(port)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log.warning("web: could not configure LAN firewall for HTTPS port %s: %s", port, exc)

#!/usr/bin/env python3
"""Bake ins MeshCom-Netz ueber den Knoten (EXTUDP), z. B. per Cron.

Nur Standardbibliothek; kein Teil der gnos-Laufzeit.  Sendet
``{"type":"msg","dst":"*","msg":TEXT}`` an ``<node_ip>:1799`` (wie die
Bake der alten DB0SEP-BBS).  ``--if-running`` sendet nur, wenn gnos laeuft
(sonst meldet die Bake eine Mailbox, die nicht antwortet).

Beispiel (Crontab auf CSL, 8/13/19/21 Uhr):
  0 8,13,19,21 * * * python3 /home/USER/gnos-ng/tools/mesh_beacon.py \\
      --config /home/USER/gnos-ng/instances/dl4qb-2/gnos.ini --if-running \\
      >> /home/USER/gnos-ng/instances/dl4qb-2/logs/beacon.log 2>&1
"""

from __future__ import annotations

import argparse
import configparser
import json
import socket
import subprocess
import sys
import time

DEFAULT_TEXT = ("DB0SEP BBS online https://qrz.com/db/db0sep | m? = read mail | "
                "m:CALL:subject:text = send mail")
MAX_MSG_BYTES = 150       # Firmware-Grenze fuer "msg" per EXTUDP
MAX_DATAGRAM = 254


def payload(text: str, dst: str = "*") -> bytes:
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("empty text")
    if len(text.encode("utf-8")) > MAX_MSG_BYTES:
        raise ValueError(f"text has {len(text.encode('utf-8'))} bytes, allowed {MAX_MSG_BYTES}")
    if not 1 <= len(dst) <= 9:
        raise ValueError(f"destination {dst!r} invalid (1-9 characters)")
    data = json.dumps({"type": "msg", "dst": dst, "msg": text},
                      ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_DATAGRAM:
        raise ValueError(f"datagram {len(data)} bytes > {MAX_DATAGRAM}")
    return data


def gnos_running(pattern: str) -> bool:
    try:
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0
    except FileNotFoundError:
        return True       # ohne pgrep nicht blockieren


def node_from_config(path: str) -> tuple[str, int]:
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    ip = cp.get("meshcom", "node_ip", fallback="").strip()
    port = cp.getint("meshcom", "port", fallback=1799)
    return ip, port


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bake ins MeshCom-Netz (EXTUDP)")
    ap.add_argument("--config", help="gnos.ini (liest [meshcom] node_ip/port)")
    ap.add_argument("--node", help="IP des Knotens (statt --config)")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--dst", default="*", help="Ziel (* = alle, Standard)")
    ap.add_argument("--text", default=DEFAULT_TEXT)
    ap.add_argument("--if-running", action="store_true",
                    help="nur senden, wenn gnos laeuft")
    ap.add_argument("--pattern", default=r"^python3? -m gnos_ng",
                    help="pgrep-Muster fuer --if-running")
    ap.add_argument("--dry-run", action="store_true", help="nur anzeigen")
    a = ap.parse_args(argv)

    node, port = (a.node or "").strip(), 1799
    if a.config:
        cfg_node, port = node_from_config(a.config)
        node = node or cfg_node
    if a.port:
        port = a.port
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if not node:
        print(f"{stamp} beacon: no node IP (--node or --config)", file=sys.stderr)
        return 2
    try:
        data = payload(a.text, a.dst)
    except ValueError as exc:
        print(f"{stamp} beacon: {exc}", file=sys.stderr)
        return 2
    if a.if_running and not gnos_running(a.pattern):
        print(f"{stamp} beacon not sent: gnos is not running")
        return 0
    if a.dry_run:
        print(f"{stamp} beacon (dry run) to {node}:{port}: {data.decode('utf-8')}")
        return 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(data, (node, port))
    print(f"{stamp} beacon to {node}:{port}: {data.decode('utf-8')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

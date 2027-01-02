"""Abbrechbarer TCP-Verbindungsaufbau fuer die APRS-Clients."""

from __future__ import annotations

import errno
import os
import select
import socket
import time


def connect_abortable(host: str, port: int, timeout: float, stop_event,
                      on_socket=None) -> socket.socket:
    """Verbindet mit Timeout und bricht ab, sobald ``stop_event`` gesetzt ist.

    ``on_socket`` wird mit dem Socket (oder ``None``) informiert, damit ein
    Aufrufer den laufenden Verbindungsaufbau von aussen schliessen kann.
    """
    deadline = time.monotonic() + float(timeout)
    last_error = None
    infos = socket.getaddrinfo(host, int(port), 0, socket.SOCK_STREAM)
    for family, socktype, proto, _canon, sockaddr in infos:
        if stop_event.is_set():
            raise OSError(errno.ECANCELED, "stopped")
        sock = socket.socket(family, socktype, proto)
        try:
            sock.setblocking(False)
            if on_socket is not None:
                on_socket(sock)
            err = sock.connect_ex(sockaddr)
            while err in (errno.EINPROGRESS, errno.EWOULDBLOCK,
                          errno.EAGAIN, errno.EALREADY):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("connect timeout")
                if stop_event.is_set():
                    raise OSError(errno.ECANCELED, "stopped")
                try:
                    _, writable, _ = select.select(
                        [], [sock], [], min(0.2, remaining))
                except (OSError, ValueError):
                    raise OSError(errno.EBADF, "socket closed")
                if writable:
                    err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    break
            if err != 0:
                raise OSError(err, os.strerror(err))
            sock.setblocking(True)
            return sock
        except Exception as exc:
            last_error = exc
            if on_socket is not None:
                on_socket(None)
            try:
                sock.close()
            except OSError:
                pass
            if stop_event.is_set():
                break
    if last_error is not None:
        raise last_error
    raise OSError("connect failed")

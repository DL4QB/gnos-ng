"""Umwandlung von AX.25-UI-Frames in TNC2-Zeilen."""

from __future__ import annotations

from typing import Optional

from .. import ax25


def frame_to_tnc2(frame: "ax25.Frame") -> Optional[str]:
    """Konvertiert einen AX.25-UI-Frame (PID 0xF0) in eine TNC2-Zeile.

    Bei ungueltigen oder nicht passenden Frames wird ``None`` geliefert.
    """
    try:
        if frame is None:
            return None
        if getattr(frame, "type", None) != "UI":
            return None
        if getattr(frame, "pid", None) != ax25.PID_NO_L3:
            return None

        src = str(frame.src).strip().upper()
        dst = str(frame.dst).strip().upper()
        if not src or not dst:
            return None

        digi_parts: list[str] = []
        for digi in getattr(frame, "digis", None) or []:
            text = str(digi).strip().upper()
            if not text:
                continue
            if getattr(digi, "c_bit", False):
                text += "*"
            digi_parts.append(text)

        header = f"{src}>{dst}"
        if digi_parts:
            header += "," + ",".join(digi_parts)

        raw_info = getattr(frame, "info", b"")
        if isinstance(raw_info, (bytes, bytearray)):
            info = bytes(raw_info).decode("utf-8", errors="replace")
        else:
            info = str(raw_info)
        info = info.replace("\r", "").replace("\n", "")
        return f"{header}:{info}"
    except Exception:
        return None

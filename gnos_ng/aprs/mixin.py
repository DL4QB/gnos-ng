"""App-Mixin zur Einbindung des APRS-Dienstes in GnosApp."""

from __future__ import annotations

from typing import Optional

from .service import AprsService


class AprsMixin:
    """Lebenszyklus-Hooks fuer den optionalen APRS-Dienst."""

    def _aprs_init(self) -> None:
        self.aprs_service: Optional[AprsService] = None

    def _aprs_start(self) -> None:
        if not self.cfg.getbool("aprs", "enabled", False):
            self.aprs_service = None
            return
        try:
            svc = AprsService(self.cfg, getattr(self, "log", None))
            svc.start()
            self.aprs_service = svc
        except Exception:
            if getattr(self, "log", None):
                self.log.exception("failed to start APRS service")
            self.aprs_service = None

    def _aprs_stop(self) -> None:
        svc = getattr(self, "aprs_service", None)
        if svc is not None:
            try:
                svc.stop()
            except Exception:
                if getattr(self, "log", None):
                    self.log.exception("failed to stop APRS service")
        self.aprs_service = None

    def _aprs_reconfigure(self) -> None:
        self._aprs_stop()
        self._aprs_start()

    def _tick_aprs(self, now: Optional[float] = None) -> None:
        svc = getattr(self, "aprs_service", None)
        if svc is None:
            return
        try:
            svc.tick(now)
        except Exception:
            if getattr(self, "log", None):
                self.log.exception("error in APRS tick")

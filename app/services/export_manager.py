# -*- coding: utf-8 -*-
"""Background CSV export with a status snapshot for the API and UI.

The old ``monitor/stop`` handler exported synchronously inside the request.
On a field database that loaded up to 200k metric rows into memory it could
block for a long time (or exhaust memory), which made a stop/restart look like
the service had frozen.  Exports now run in one background thread and the
request returns immediately with a status that the caller can poll.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from app.config import Settings

if TYPE_CHECKING:
    from app.storage import Repository

logger = logging.getLogger(__name__)


class ExportManager:
    def __init__(self, repo: Repository, settings: Settings):
        self.repo = repo
        self.settings = settings
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {
            "state": "idle",
            "started_at": None,
            "finished_at": None,
            "result": {},
            "error": None,
        }

    def _snapshot_locked(self) -> dict[str, Any]:
        snapshot = dict(self._status)
        snapshot["result"] = dict(self._status.get("result") or {})
        return snapshot

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._snapshot_locked()
            self._status = {
                "state": "running",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "result": {},
                "error": None,
            }
            thread = threading.Thread(
                target=self._run, name="noise-export", daemon=True)
            self._thread = thread
        logger.info("export start export_dir=%s", self.settings.export_dir)
        thread.start()
        return self.snapshot()

    def wait(self, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        return self.snapshot()

    def _run(self) -> None:
        started = time.monotonic()
        try:
            result = self.repo.export_results_csv(self.settings.export_dir)
        except Exception as exc:
            logger.exception("export failed export_dir=%s",
                             self.settings.export_dir)
            with self._lock:
                self._status.update({
                    "state": "failed",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "result": {},
                    "error": str(exc),
                })
            return
        elapsed = time.monotonic() - started
        logger.info("export done files=%d elapsed_s=%.2f",
                    len(result), elapsed)
        with self._lock:
            self._status.update({
                "state": "done",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "result": result,
                "error": None,
            })

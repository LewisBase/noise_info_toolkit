# -*- coding: utf-8 -*-
"""File watcher + single worker that runs the streaming pipeline into SQLite.

The watcher only enqueues paths; DSP/DB work happens in a separate worker so
that ``observer.join()`` never waits for a long file.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import Settings
from app.domain.calibration import Calibration
from app.dsp.event_detector import EventConfig
from app.io.tdms_source import TdmsChannelSource
from app.services.anomalies import AnomalyService
from app.services.event_audio import EventAudioCapture
from app.services.event_bus import EventBus
from app.services.streaming_pipeline import PipelineConfig, process_tdms_file
from app.storage import Database, Repository

logger = logging.getLogger(__name__)


def wait_stable(path: Path, stable_s: float = 2.0,
                timeout_s: float = 300.0) -> bool:
    deadline = time.monotonic() + timeout_s
    last = None
    changed_at = time.monotonic()
    while time.monotonic() < deadline:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return False
        signature = (stat.st_size, stat.st_mtime_ns)
        now = time.monotonic()
        if signature != last:
            last = signature
            changed_at = now
        elif now - changed_at >= stable_s:
            return True
        time.sleep(0.5)
    return False


class ProcessingService:
    def __init__(self, settings: Settings, database: Database | None = None,
                 queue_size: int = 1000, event_bus: EventBus | None = None):
        self.settings = settings
        self.database = database or Database(settings.db_path)
        self.repo = Repository(self.database)
        self.event_bus = event_bus
        self.anomalies = AnomalyService(sink=self._record_system_event)
        self._queue: queue.Queue[Path] = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._observer = None
        self._last_error: str | None = None
        self._started = False
        self.started_at_utc = None
        self._captures: dict[tuple[str, str], EventAudioCapture] = {}
        self._last_file_results: dict[tuple[str, str], int] = {}
        self._known_files: dict[Path, tuple[int, int]] = {}

    def _record_system_event(self, event) -> int:
        event_id = self.repo.insert_system_event(event)
        if self.event_bus is not None:
            self.event_bus.publish({
                "type": "system_event",
                "item": {
                    "id": event_id, "code": event.code,
                    "severity": event.severity, "message": event.message,
                    "start_utc": event.start_utc.isoformat(),
                },
            })
        return event_id

    # ---------------- lifecycle ----------------
    def start(self) -> None:
        self._started = True
        self.started_at_utc = datetime.now(timezone.utc)
        logger.info("monitor start watch_dir=%s", self.settings.watch_dir)
        self.scan_existing()
        self._start_watcher()
        self._worker.start()

    def stop(self, timeout: float = 30.0) -> None:
        logger.info("monitor stop watch_dir=%s", self.settings.watch_dir)
        self._stop.set()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
        if self._worker.is_alive():
            self._worker.join(timeout=timeout)
        if self._worker.is_alive():
            self.anomalies.record(
                "worker_stop_timeout", 2,
                f"worker still alive after {timeout}s")
        self._flush_captures()
        self._observer = None
        self._started = False

    def scan_existing(self) -> int:
        count = 0
        for path in sorted(self.settings.watch_dir.rglob("*.tdms")):
            if self._enqueue(path):
                count += 1
        return count

    def _enqueue(self, path: Path) -> bool:
        if path.suffix.lower() != ".tdms" or not path.is_file():
            return False
        try:
            stat = path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            return False
        if self._known_files.get(path) == signature:
            return False
        self._known_files[path] = signature
        try:
            self._queue.put_nowait(path)
            return True
        except queue.Full:
            self.anomalies.record("queue_overflow", 3,
                                  f"queue full while enqueueing {path}")
            return False

    def _start_watcher(self) -> None:
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            self.anomalies.record("watchdog_missing", 2,
                                  "watchdog not installed; scan-only mode")
            return

        service = self

        class Handler(FileSystemEventHandler):
            def on_created(self, event):
                if not event.is_directory:
                    service._enqueue(Path(event.src_path))

            def on_moved(self, event):
                if not event.is_directory:
                    service._enqueue(Path(event.dest_path))

            def on_closed(self, event):
                if not event.is_directory:
                    service._enqueue(Path(event.src_path))

        try:
            self._observer = Observer()
            self._observer.schedule(Handler(), str(self.settings.watch_dir),
                                    recursive=False)
            self._observer.start()
        except Exception as exc:
            self._observer = None
            logger.exception("watchdog startup failed; using polling scanner")
            self.anomalies.record(
                "watchdog_start_failed", 2,
                f"watchdog failed; polling scanner active: {exc}")

    # ---------------- worker ----------------
    def _run(self) -> None:
        last_scan = 0.0
        while not self._stop.is_set():
            # If inotify/watchdog is unavailable (for example the Windows or
            # container inotify limit is exhausted), keep working by polling.
            if self._observer is None:
                now = time.monotonic()
                if now - last_scan >= 2.0:
                    last_scan = now
                    self.scan_existing()
            try:
                path = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if wait_stable(path, self.settings.stable_seconds):
                    self.process_path(path)
            except Exception as exc:  # keep the worker alive
                self._last_error = str(exc)
                logger.exception("file processing failed: %s", path)
                self.anomalies.record("file_processing_error", 3,
                                      f"{path}: {exc}")

    def process_path(self, path: str | Path,
                     channel: str | None = None) -> None:
        path = Path(path)
        if channel:
            internal = TdmsChannelSource.list_channels(path)
            # Explicit channel can be a logical name (e.g. CH1 from a file
            # whose internal channel is "Microphone") or an internal name.
            source_channel = channel if channel in internal else (
                internal[0] if internal else None)
            pairs = [(channel, source_channel)]
        else:
            pairs = TdmsChannelSource.channel_plan(path)
        for logical, source_channel in pairs:
            self._process_channel(path, logical, source_channel)

    def _event_settings(self) -> tuple[EventConfig, float, float, float, float]:
        defaults = EventConfig()
        raw = self.repo.get_app_config("event_config") or {}
        fields = {
            name: raw.get(name, getattr(defaults, name))
            for name in defaults.__dataclass_fields__
        }
        try:
            event_config = EventConfig(**fields)
        except (TypeError, ValueError):
            event_config = defaults
        return (
            event_config,
            float(raw.get("pre_s", self.settings.event_pre_s)),
            float(raw.get("post_s", self.settings.event_post_s)),
            float(raw.get("max_s", self.settings.event_max_s)),
            float(raw.get("min_gap_s", self.settings.event_min_gap_s)),
        )

    def _process_channel(self, path: Path, channel: str,
                         source_channel: str | None = None) -> None:
        stat = path.stat()
        job = self.repo.get_or_create_job(
            file_path=str(path), channel=channel,
            file_size=stat.st_size, file_mtime_ns=stat.st_mtime_ns)
        if job["status"] == "done":
            return
        logger.info("process start file=%s channel=%s", path.name, channel)
        self.repo.mark_job(job["id"], "running")
        current_cal = self.repo.current_calibration()
        calibration_id = current_cal.get("id") if current_cal else None
        session_id = self.repo.get_or_create_session(
            channel, calibration_id=calibration_id)
        file_result_id = self.repo.get_or_create_file_result(
            str(path), channel, stat.st_size, stat.st_mtime_ns,
            job_id=job["id"], session_id=session_id)
        event_config, pre_s, post_s, max_s, min_gap_s = self._event_settings()
        config = PipelineConfig(
            read_window_s=self.settings.read_window_s,
            analysis_step_s=self.settings.analysis_step_s,
            persist_window_s=self.settings.persist_window_s,
            band_order=self.settings.band_order,
            event_pre_s=pre_s,
            event_post_s=post_s,
            event_max_s=max_s,
            event_min_gap_s=min_gap_s,
            event_dir=self.settings.event_dir,
            event_config=event_config,
        )
        try:
            key = (session_id, channel)
            source = TdmsChannelSource(
                path, channel=source_channel,
                fallback_fs=self.settings.tdms_fallback_fs)
            file_calibration = source.calibration()
            # A file with an explicit Pa/V sensitivity is authoritative.  A
            # raw/counts file uses the latest system calibration record.
            if not file_calibration.calibrated and current_cal and current_cal.get("calibrated"):
                file_calibration = Calibration(
                    name=str(current_cal.get("name", "system")),
                    unit=str(current_cal.get("unit", "counts")),
                    pa_per_unit=float(current_cal.get("pa_per_unit", 1.0)),
                    offset_pa=float(current_cal.get("offset_pa", 0.0)),
                    offset_db=float(current_cal.get("offset_db", 0.0)),
                    calibrated=True,
                )
            result = process_tdms_file(
                path, config, channel=channel,
                source=source,
                calibration=file_calibration,
                fallback_fs=self.settings.tdms_fallback_fs,
                capture=self._captures.get(key),
                flush_capture=False,
                on_window=lambda row, fid=file_result_id: self._on_window(
                    session_id, channel, row, fid),
                on_event=lambda clip, fid=file_result_id: self._on_event(
                    session_id, channel, clip, fid),
            )
            if result.capture is not None:
                self._captures[key] = result.capture
            self._last_file_results[key] = file_result_id
            overload_count = sum(1 for item in result.metrics if item.overload)
            invalid_ratio = (
                sum(1 for item in result.metrics if not item.valid)
                / len(result.metrics) if result.metrics else 0.0)
            self.repo.finalize_file_result(
                file_result_id, result.summary, status="done",
                event_count=len(result.events),
                sample_rate=result.sample_rate)
            self.repo.update_file_result_counts(
                file_result_id, overload_count, invalid_ratio)
        except Exception as exc:
            logger.exception("process failed file=%s channel=%s", path.name,
                             channel)
            self.repo.finalize_file_result(
                file_result_id, None, status="failed", error=str(exc))
            self.repo.mark_job(job["id"], "failed", str(exc))
            raise
        self.repo.mark_job(job["id"], "done")
        logger.info("process done file=%s channel=%s", path.name, channel)

    def _on_window(self, session_id: str, channel: str, row,
                   file_result_id: int | None = None) -> None:
        self.repo.insert_time_history(session_id, row,
                                      file_result_id=file_result_id)
        if self.event_bus is not None:
            latest = self.repo.latest_time_history(channel)
            if latest is not None:
                self.event_bus.publish({"type": "metric", "item": latest})

    def _on_event(self, session_id: str, channel: str, clip,
                  file_result_id: int | None = None) -> None:
        self.repo.insert_event(session_id, channel, clip,
                               file_result_id=file_result_id)
        if self.event_bus is not None:
            self.event_bus.publish({"type": "event", "item": clip.to_dict()})

    def _flush_captures(self) -> None:
        for (session_id, channel), capture in list(self._captures.items()):
            try:
                clip = capture.flush()
                if clip is not None:
                    self._on_event(
                        session_id, channel, clip,
                        self._last_file_results.get((session_id, channel)))
            except Exception as exc:
                self.anomalies.record(
                    "event_flush_error", 2,
                    f"{session_id}/{channel}: {exc}")
            finally:
                self._captures.pop((session_id, channel), None)
                self._last_file_results.pop((session_id, channel), None)

    def status(self) -> dict:
        return {
            "running": self._started,
            "monitoring": self._started,
            "watching": self._observer is not None,
            "queue_depth": self._queue.qsize(),
            "last_error": self._last_error,
            "retention_mode": self.settings.retention_mode,
            "watch_dir": str(self.settings.watch_dir),
            "started_at": (self.started_at_utc.isoformat()
                           if self.started_at_utc else None),
            "worker_alive": self._worker.is_alive(),
        }

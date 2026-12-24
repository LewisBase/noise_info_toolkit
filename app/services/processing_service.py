# -*- coding: utf-8 -*-
"""File watcher + single worker that runs the streaming pipeline into SQLite.

The watcher only enqueues paths; DSP/DB work happens in a separate worker so
that ``observer.join()`` never waits for a long file.
"""
from __future__ import annotations

import logging
from dataclasses import asdict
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
                timeout_s: float = 300.0,
                stop_event: threading.Event | None = None) -> bool:
    deadline = time.monotonic() + timeout_s
    last = None
    changed_at = time.monotonic()
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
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
                 queue_size: int = 0, event_bus: EventBus | None = None):
        # ``queue_size=0`` means an unbounded queue.  A bounded queue used to
        # silently drop the tail of a startup backlog (for example 14k files
        # after a multi-day outage) once it reached 1000 entries.
        self.settings = settings
        self.database = database or Database(settings.db_path)
        self.repo = Repository(self.database)
        self.event_bus = event_bus
        self.anomalies = AnomalyService(sink=self._record_system_event)
        self._queue: queue.Queue[Path] = queue.Queue(maxsize=queue_size)
        self._enqueue_lock = threading.Lock()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._observer = None
        self._last_error: str | None = None
        self._started = False
        self.started_at_utc = None
        self._captures: dict[tuple[str, str], EventAudioCapture] = {}
        self._last_file_results: dict[tuple[str, str], int] = {}
        self._known_files: dict[Path, tuple[int, int]] = {}
        self._last_scan_at_utc = None
        self._last_scan_found = 0
        self._last_scan_enqueued = 0
        self._processed_results = 0
        self._last_processed_at_utc = None
        self._last_processed_file: str | None = None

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
        # Start the watcher before the scan so files created during a long
        # backlog scan are not missed.  The worker then drains while scanning
        # instead of filling the queue before any processing can begin.
        self._start_watcher()
        self._worker.start()
        self.scan_existing()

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
        found = 0
        enqueued = 0
        candidates: list[tuple[int, str, Path]] = []
        try:
            for path in self.settings.watch_dir.rglob("*.tdms"):
                if self._stop.is_set():
                    break
                if path.suffix.lower() != ".tdms" or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                found += 1
                candidates.append((stat.st_mtime_ns, str(path), path))
        except OSError:
            logger.exception("scan existing failed watch_dir=%s",
                             self.settings.watch_dir)
            candidates = []
        # Process oldest files first.  Sorting by path put every CH1 file
        # before CH2 (and all old date folders first), starving other channels.
        candidates.sort(key=lambda item: (item[0], item[1]))
        for _, _, path in candidates:
            if self._stop.is_set():
                break
            if self._enqueue(path):
                enqueued += 1
        self._last_scan_at_utc = datetime.now(timezone.utc)
        self._last_scan_found = found
        self._last_scan_enqueued = enqueued
        if found or enqueued:
            logger.info(
                "scan existing watch_dir=%s found=%d enqueued=%d queue=%d",
                self.settings.watch_dir, found, enqueued,
                self._queue.qsize())
        return enqueued

    def requeue_quarantined(self, channel: str | None = None) -> int:
        """Retry files held for missing calibration after calibration changes."""
        if not self._started or not self._worker.is_alive():
            return 0
        count = 0
        for raw in self.repo.job_file_paths(
                ("quarantined",), channel=channel, calibration_only=True):
            path = Path(raw)
            with self._enqueue_lock:
                self._known_files.pop(path, None)
            if self._enqueue(path):
                count += 1
        if count:
            logger.info("requeued %d quarantined files", count)
        return count

    def _enqueue(self, path: Path) -> bool:
        if path.suffix.lower() != ".tdms" or not path.is_file():
            return False
        try:
            stat = path.stat()
            signature = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            return False
        overflow = False
        with self._enqueue_lock:
            if self._known_files.get(path) == signature:
                return False
            try:
                self._queue.put_nowait(path)
            except queue.Full:
                overflow = True
            else:
                # Only remember files that actually entered the queue.  Marking
                # a dropped file as known prevented every future rescan from
                # retrying it.
                self._known_files[path] = signature
                return True
        if overflow:
            # Keep the anomaly event for the UI, but also make it visible in
            # backend.log instead of failing silently.
            logger.error("queue overflow while enqueueing %s (queue_size=%d)",
                         path, self._queue.maxsize)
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
            # Field recordings are written into date/session subdirectories
            # below the configured root, so a non-recursive watch misses every
            # new file until the next manual restart.
            self._observer.schedule(Handler(), str(self.settings.watch_dir),
                                    recursive=True)
            self._observer.start()
        except Exception as exc:
            self._observer = None
            logger.exception("watchdog startup failed; using polling scanner")
            self.anomalies.record(
                "watchdog_start_failed", 2,
                f"watchdog failed; polling scanner active: {exc}")

    # ---------------- worker ----------------
    def _run(self) -> None:
        last_scan = time.monotonic()
        while not self._stop.is_set():
            # With a healthy watchdog this is a low-frequency safety net that
            # catches missed events and retries queue-overflow files.  Without
            # a watchdog it falls back to the original 2 s polling loop.
            interval = (2.0 if self._observer is None else
                        max(1.0, float(self.settings.rescan_interval_s)))
            now = time.monotonic()
            if now - last_scan >= interval:
                last_scan = now
                self.scan_existing()
            try:
                path = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                stable = wait_stable(
                    path, self.settings.stable_seconds,
                    stop_event=self._stop)
                if stable and not self._stop.is_set():
                    self.process_path(path)
            except Exception as exc:  # keep the worker alive
                self._last_error = str(exc)
                logger.exception("file processing failed: %s", path)
                self.anomalies.record("file_processing_error", 3,
                                      f"{path}: {exc}")

    def process_path(self, path: str | Path,
                     channel: str | None = None) -> None:
        path = Path(path)
        pairs = TdmsChannelSource.channel_plan(path)
        if channel:
            # A logical name such as CH1:Right must resolve to Right, even
            # when the first physical channel in the file is Left.
            selected = [entry for entry in pairs if entry[0] == channel]
            if not selected:
                selected = [(channel, source) for _, source in pairs if source == channel]
            if len(selected) != 1:
                raise ValueError(f"missing or ambiguous TDMS channel {channel!r}")
            pairs = selected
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
        if stat.st_size > self.settings.max_file_bytes:
            message = (f"file size {stat.st_size} exceeds max_file_bytes "
                       f"{self.settings.max_file_bytes}")
            logger.warning("%s file=%s channel=%s", message, path.name, channel)
            self.anomalies.record("file_too_large", 3, f"{path}: {message}")
            self.repo.mark_job(job["id"], "quarantined", message)
            return

        calibration_id = None
        snapshot = None
        source = None
        source_handed_off = False
        file_result_id: int | None = None
        try:
            source = TdmsChannelSource(
                path, channel=source_channel,
                fallback_fs=self.settings.tdms_fallback_fs)
            file_calibration = source.calibration()
            origin = "tdms" if file_calibration.calibrated else "raw"
            applied = {}
            if not file_calibration.calibrated:
                current = self.repo.current_calibration(channel)
                if (current and current["calibrated"]
                        and current["unit"].strip().casefold()
                        == file_calibration.unit.strip().casefold()):
                    applied = current
                    calibration_id = current["id"]
                    origin = "channel" if current["channel"] else "global"
                    file_calibration = Calibration(**{
                        k: current[k] for k in Calibration.__dataclass_fields__})
            snapshot = {**applied, **asdict(file_calibration), "source": origin,
                        "id": calibration_id, "logical_channel": channel}
            if self.settings.require_calibration and not file_calibration.calibrated:
                message = "calibration required before processing"
                logger.warning("%s file=%s channel=%s", message,
                               path.name, channel)
                self.anomalies.record("calibration_required", 2,
                                      f"{path}: {message}")
                self.repo.mark_job(job["id"], "quarantined", message)
                try:
                    source.close()
                finally:
                    source = None
                return

            logger.info("process start file=%s channel=%s", path.name, channel)
            self.repo.mark_job(job["id"], "running")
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
                event_audio_subtype=self.settings.event_audio_subtype,
                event_dir=self.settings.event_dir,
                event_config=event_config,
            )
            key = (session_id, channel)
            # Close any pending event before switching calibration/session.
            for old_key in list(self._captures):
                if old_key[1] == channel and old_key != key:
                    self._flush_captures(old_key)
            source_handed_off = True
            result = process_tdms_file(
                path, config, channel=channel,
                source=source,
                calibration=file_calibration,
                fallback_fs=self.settings.tdms_fallback_fs,
                capture=self._captures.get(key),
                flush_capture=False,
                on_window=lambda row, fid=file_result_id: self._on_window(
                    session_id, channel, row, fid, calibration_id),
                on_event=lambda clip, fid=file_result_id: self._on_event(
                    session_id, channel, clip, fid),
            )
            source = None  # process_tdms_file closes the source in finally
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
                sample_rate=result.sample_rate, calibration=snapshot)
            self.repo.update_file_result_counts(
                file_result_id, overload_count, invalid_ratio)
        except Exception as exc:
            logger.exception("process failed file=%s channel=%s", path.name,
                             channel)
            if file_result_id is not None:
                self.repo.finalize_file_result(
                    file_result_id, None, status="failed", error=str(exc),
                    calibration=snapshot)
            self.repo.mark_job(job["id"], "failed", str(exc))
            if source is not None and not source_handed_off:
                try:
                    source.close()
                except Exception:
                    logger.exception("failed to close source for %s", path)
            raise
        self.repo.mark_job(job["id"], "done")
        self._processed_results += 1
        self._last_processed_at_utc = datetime.now(timezone.utc)
        self._last_processed_file = str(path)
        logger.info("process done file=%s channel=%s", path.name, channel)

    def _on_window(self, session_id: str, channel: str, row,
                   file_result_id: int | None = None,
                   calibration_id: int | None = None) -> None:
        row.calibration_id = calibration_id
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
            self.event_bus.publish({"type": "event", "item": {**clip.to_dict(), "channel": channel}})

    def _flush_captures(self, only: tuple[str, str] | None = None) -> None:
        for (session_id, channel), capture in list(self._captures.items()):
            if only is not None and only != (session_id, channel):
                continue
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
            "queue_limit": self._queue.maxsize,
            "last_error": self._last_error,
            "retention_mode": self.settings.retention_mode,
            "watch_dir": str(self.settings.watch_dir),
            "started_at": (self.started_at_utc.isoformat()
                           if self.started_at_utc else None),
            "worker_alive": self._worker.is_alive(),
            "last_scan_at": (self._last_scan_at_utc.isoformat()
                             if self._last_scan_at_utc else None),
            "last_scan_found": self._last_scan_found,
            "last_scan_enqueued": self._last_scan_enqueued,
            "processed_results": self._processed_results,
            "last_processed_at": (self._last_processed_at_utc.isoformat()
                                  if self._last_processed_at_utc else None),
            "last_processed_file": self._last_processed_file,
            "rescan_interval_s": self.settings.rescan_interval_s,
        }

# -*- coding: utf-8 -*-
"""ProcessingService -> SQLite end-to-end test (real TDMS)."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from app.config import Settings
import app.services.processing_service as processing_module
from app.services.processing_service import ProcessingService, wait_stable
from app.storage import Database


def _tdms_writer():
    """Import TDMS only for tests that need it; keep pure-Python tests runnable."""
    pytest.importorskip("nptdms")
    from nptdms import ChannelObject, TdmsWriter
    return ChannelObject, TdmsWriter


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        watch_dir=tmp_path / "audio", db_path=tmp_path / "db" / "noise.db",
        log_dir=tmp_path / "log", event_dir=tmp_path / "events",
        temp_dir=tmp_path / "temp", trash_dir=tmp_path / "trash",
        retention_mode="debug",
    )


def test_process_path_writes_rows_and_events(tmp_path: Path) -> None:
    ChannelObject, TdmsWriter = _tdms_writer()
    fs, seconds = 8000, 3
    t = np.arange(fs * seconds) / fs
    rms = 20e-6 * 10 ** (94 / 20)
    signal = rms * np.sqrt(2) * np.sin(2 * np.pi * 1000 * t)
    path = tmp_path / "CH1.tdms"
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([ChannelObject(
            "NoiseData", "CH1", signal,
            properties={
                "wf_increment": 1 / fs,
                "wf_start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
                "unit_string": "Pa",
            })])

    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)
    service.process_path(path)
    service.stop()   # flush the session-level event capture
    latest = service.repo.latest_time_history("CH1")
    assert latest is not None
    assert latest["laeq"] == pytest.approx(94.0, abs=0.7)
    events = service.repo.list_events(channel="CH1")
    assert len(events) == 1
    assert Path(events[0]["audio_path"]).is_file()
    files = service.repo.list_file_results(channel="CH1")
    assert len(files) == 1
    assert files[0]["status"] == "done"
    assert files[0]["file_name"] == "CH1.tdms"
    rows = service.repo.file_result_metrics(files[0]["id"])
    assert rows and rows[0]["file_result_id"] == files[0]["id"]
    assert events[0]["file_result_id"] == files[0]["id"]
    # Debug retention must never delete source audio.
    assert path.is_file()
    db.close()


def test_filename_channel_prefix_overrides_internal_name(tmp_path: Path) -> None:
    """Field files distinguish CH1/CH2 by name, not by TDMS channel name."""
    ChannelObject, TdmsWriter = _tdms_writer()
    fs, seconds = 8000, 2
    t = np.arange(fs * seconds) / fs
    rms = 20e-6 * 10 ** (94 / 20)
    signal = rms * np.sqrt(2) * np.sin(2 * np.pi * 1000 * t)
    path = tmp_path / "CH2_20261205_152251.tdms"
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([ChannelObject(
            "NoiseData", "Microphone", signal,
            properties={
                "wf_increment": 1 / fs,
                "wf_start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
                "unit_string": "Pa",
            })])

    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)
    service.process_path(path)
    service.stop()

    assert service.repo.latest_time_history("CH2") is not None
    files = service.repo.list_file_results(channel="CH2")
    assert len(files) == 1
    assert files[0]["channel"] == "CH2"
    assert service.repo.list_file_results(channel="Microphone") == []
    db.close()


def test_system_calibration_converts_raw_counts_to_spl(tmp_path: Path) -> None:
    """A raw/counts TDMS uses the latest system calibration record."""
    ChannelObject, TdmsWriter = _tdms_writer()
    from app.domain.calibration import Calibration

    fs, seconds = 8000, 2
    t = np.arange(fs * seconds) / fs
    raw_rms = 0.1
    signal = raw_rms * np.sqrt(2) * np.sin(2 * np.pi * 1000 * t)
    path = tmp_path / "raw_mic.tdms"
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([ChannelObject(
            "NoiseData", "Microphone", signal,
            properties={"wf_increment": 1 / fs,
                        "wf_start_time": datetime(2026, 1, 1, tzinfo=timezone.utc)})])

    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)
    target_pa = 20e-6 * 10 ** (94 / 20)
    service.repo.add_calibration(
        Calibration(name="cal-94", unit="counts",
                    pa_per_unit=target_pa / raw_rms, calibrated=True),
        "cal-94", "test")
    service.process_path(path)
    service.stop()

    files = service.repo.list_file_results(channel="Microphone")
    assert len(files) == 1
    assert files[0]["calibrated"] is True
    assert files[0]["level_unit"] == "dB SPL"
    assert files[0]["laeq"] == pytest.approx(94.0, abs=0.8)
    status = service.status()
    assert status["processed_results"] == 1
    assert status["last_processed_at"] is not None
    db.close()


def test_scan_existing_recurses_and_orders_by_mtime(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)
    nested = settings.watch_dir / "20261215" / "session"
    nested.mkdir(parents=True)
    old = settings.watch_dir / "CH1_old.tdms"
    new = nested / "CH2_new.tdms"
    old.write_bytes(b"1")
    new.write_bytes(b"2")
    old_time = time.time() - 100
    os.utime(old, (old_time, old_time))

    assert service.scan_existing() == 2
    queued = []
    while not service._queue.empty():
        queued.append(service._queue.get_nowait())
    assert [path.name for path in queued] == ["CH1_old.tdms", "CH2_new.tdms"]
    assert service.status()["last_scan_found"] == 2
    assert service.status()["last_scan_enqueued"] == 2
    service.stop()
    db.close()


def test_watcher_is_recursive(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)

    class FakeObserver:
        def __init__(self):
            self.schedule_args = None
            self.started = False

        def schedule(self, handler, path, recursive=False):
            self.schedule_args = (path, recursive)

        def start(self):
            self.started = True

        def stop(self):
            pass

        def join(self, timeout=None):
            pass

    monkeypatch.setattr("watchdog.observers.Observer", FakeObserver)
    service._start_watcher()
    assert service._observer.started is True
    assert service._observer.schedule_args == (str(settings.watch_dir), True)
    service.stop()
    db.close()


def test_wait_stable_can_be_cancelled(tmp_path: Path) -> None:
    path = tmp_path / "CH1_wait.tdms"
    path.write_bytes(b"x")
    stop = threading.Event()
    stop.set()
    started = time.monotonic()
    assert wait_stable(path, stable_s=5.0, timeout_s=30.0,
                       stop_event=stop) is False
    assert time.monotonic() - started < 1.0


def test_stop_cancels_inflight_wait_and_skips_processing(
        tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db)
    service._start_watcher = lambda: None
    service._observer = None
    entered = threading.Event()
    processed = []

    def blocking_wait(path, stable_s=2.0, timeout_s=300.0, stop_event=None):
        assert stop_event is not None
        entered.set()
        stop_event.wait(2.0)
        return False

    monkeypatch.setattr(processing_module, "wait_stable", blocking_wait)
    monkeypatch.setattr(service, "process_path",
                        lambda path, channel=None: processed.append(path))
    service.start()
    path = settings.watch_dir / "CH1_stop.tdms"
    path.write_bytes(b"x")
    assert service._enqueue(path) is True
    assert entered.wait(2.0)

    service.stop(timeout=1.0)
    assert processed == []
    assert service._worker.is_alive() is False
    db.close()


def test_queue_overflow_is_logged_and_retried(
        tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    service = ProcessingService(settings, db, queue_size=1)
    first = settings.watch_dir / "CH1_a.tdms"
    second = settings.watch_dir / "CH1_b.tdms"
    first.write_bytes(b"1")
    second.write_bytes(b"2")
    errors = []
    monkeypatch.setattr(
        processing_module.logger, "error",
        lambda message, *args: errors.append(message % args))

    assert service._enqueue(first) is True
    assert service._enqueue(second) is False
    assert any("queue overflow" in message for message in errors)
    assert second not in service._known_files
    events = service.repo.list_system_events(limit=5)
    assert any(item["code"] == "queue_overflow" for item in events)

    service._queue.get_nowait()  # worker would have consumed the first path
    assert service._enqueue(second) is True
    assert second in service._known_files
    service.stop()
    db.close()

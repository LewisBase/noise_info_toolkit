# -*- coding: utf-8 -*-
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from app.domain.calibration import Calibration
from app.domain.metrics import Metrics
from app.dsp.filters import design_bands, design_weighting
from app.dsp.processor import QCThresholds, StreamingNoiseProcessor
from app.storage import Database, Repository


def _metrics():
    fs = 8000
    t = np.arange(fs) / fs
    x = 20e-6 * np.sqrt(2) * 10 ** (94 / 20) * np.sin(2 * np.pi * 1000 * t)
    p = StreamingNoiseProcessor(
        fs, design_weighting(fs), design_bands(fs), Calibration.pa(),
        QCThresholds())
    return p.process_block(x, datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0, "CH1")


def test_time_history_roundtrip(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    sid = repo.create_session("CH1")
    metrics = _metrics()
    repo.insert_time_history(sid, metrics)
    latest = repo.latest_time_history("CH1")
    assert latest is not None
    assert latest["laeq"] == metrics.laeq
    assert latest["freq_spl"]["1kHz"] == metrics.freq_spl[4]
    history = repo.list_time_history("CH1")
    assert len(history) == 1
    db.close()


def _file_result(tmp_path: Path, repo: Repository, session_id: str,
                 name: str = "CH1_001.tdms") -> int:
    source = tmp_path / name
    source.write_bytes(b"x")
    stat = source.stat()
    return repo.get_or_create_file_result(
        str(source), "CH1", stat.st_size, stat.st_mtime_ns,
        session_id=session_id)


def test_same_file_window_is_not_duplicated(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    sid = repo.create_session("CH1")
    fid = _file_result(tmp_path, repo, sid)
    metrics = _metrics()

    first = repo.insert_time_history(sid, metrics, file_result_id=fid)
    second = repo.insert_time_history(sid, metrics, file_result_id=fid)

    assert first == second
    assert repo.count_time_history("CH1") == 1
    assert len(repo.list_time_history("CH1")) == 1
    db.close()


def test_startup_dedupes_existing_duplicate_windows(tmp_path: Path) -> None:
    path = tmp_path / "noise.db"
    db = Database(path)
    repo = Repository(db)
    sid = repo.create_session("CH1")
    fid = _file_result(tmp_path, repo, sid)
    metrics = _metrics()
    repo.insert_time_history(sid, metrics, file_result_id=fid)
    with db.engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO time_history "
            "(session_id, file_result_id, channel, timestamp_utc, duration_s) "
            "VALUES (?, ?, ?, ?, ?)",
            (sid, fid, "CH1",
             metrics.timestamp_utc.isoformat(timespec="microseconds"),
             metrics.duration_s))
        assert conn.exec_driver_sql(
            "SELECT COUNT(*) FROM time_history").scalar() == 2
    db.close()

    reopened = Database(path)
    assert Repository(reopened).count_time_history("CH1") == 1
    reopened.close()


def test_iter_and_recent_time_history(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    sid = repo.create_session("CH1")
    fid = _file_result(tmp_path, repo, sid)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(3):
        repo.insert_time_history(sid, Metrics(
            timestamp_utc=base + timedelta(seconds=10 * index),
            duration_s=10.0, laeq=90.0 + index, channel="CH1"),
            file_result_id=fid)

    assert [row["laeq"] for row in repo.iter_time_history("CH1")] == [
        90.0, 91.0, 92.0]
    assert [row["laeq"] for row in
            repo.list_recent_time_history("CH1", limit=2)] == [91.0, 92.0]
    db.close()


def test_session_lifecycle(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    sid = repo.create_session("CH1", operator="tester")
    assert repo.current_session("CH1")["id"] == sid
    repo.close_session(sid, 3.0)
    assert repo.current_session("CH1") is None
    assert repo.list_sessions()[0]["state"] == "stopped"
    db.close()


def test_one_running_session_per_channel(tmp_path: Path) -> None:
    from app.storage import Database, Repository
    db = Database(tmp_path / "sessions.db")
    repo = Repository(db)
    first = repo.create_session("CH1")
    second = repo.create_session("CH1")
    current = repo.current_session("CH1")
    assert current["id"] == second
    sessions = {item["id"]: item for item in repo.list_sessions()}
    assert sessions[first]["state"] == "stopped"
    assert sessions[second]["state"] == "running"
    db.close()


def test_requeued_job_clears_finished_at(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    source = tmp_path / "CH1_retry.tdms"
    source.write_bytes(b"x")
    stat = source.stat()
    job = repo.get_or_create_job(
        file_path=str(source), channel="CH1",
        file_size=stat.st_size, file_mtime_ns=stat.st_mtime_ns)
    repo.mark_job(job["id"], "quarantined", "calibration required")
    assert repo.list_jobs(status="quarantined")[0]["finished_at"] is not None
    repo.mark_job(job["id"], "running")
    running = repo.list_jobs(status="running")[0]
    assert running["finished_at"] is None
    db.close()

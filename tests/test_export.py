# -*- coding: utf-8 -*-
from datetime import datetime, timezone
from pathlib import Path

from app.config import Settings
from app.domain.metrics import Metrics
from app.services.export_manager import ExportManager
from app.storage import Database, Repository


def _add_window(repo: Repository, session: str, channel: str, tmp_path: Path,
                name: str, laeq: float) -> None:
    source = tmp_path / name
    source.write_bytes(b"x")
    stat = source.stat()
    fid = repo.get_or_create_file_result(
        str(source), channel, stat.st_size, stat.st_mtime_ns, session_id=session)
    metrics = Metrics(timestamp_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
                      duration_s=1.0, laeq=laeq, lceq=laeq, lzeq=laeq,
                      freq_spl=(laeq,) * 9, channel=channel, calibrated=True)
    repo.insert_time_history(session, metrics, file_result_id=fid)
    repo.finalize_file_result(fid, metrics, sample_rate=8000)


def test_export_results_csv_is_per_channel(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    ch1 = repo.create_session("CH1")
    ch2 = repo.create_session("CH2")
    _add_window(repo, ch1, "CH1", tmp_path, "CH1_001.tdms", 94.0)
    _add_window(repo, ch2, "CH2", tmp_path, "CH2_001.tdms", 80.0)

    paths = repo.export_results_csv(tmp_path / "exports")

    assert "metrics:CH1" in paths and "metrics:CH2" in paths
    assert "file_results:CH1" in paths and "file_results:CH2" in paths
    ch1_csv = Path(paths["metrics:CH1"])
    ch2_csv = Path(paths["metrics:CH2"])
    assert ch1_csv.name.startswith("results_CH1_")
    assert ch2_csv.name.startswith("results_CH2_")
    assert ch1_csv != ch2_csv

    ch1_text = ch1_csv.read_text(encoding="utf-8-sig")
    ch2_text = ch2_csv.read_text(encoding="utf-8-sig")
    assert "timestamp_utc" in ch1_text
    assert "94.0" in ch1_text and "80.0" not in ch1_text
    assert "80.0" in ch2_text and "94.0" not in ch2_text

    files_ch1 = Path(paths["file_results:CH1"]).read_text(encoding="utf-8-sig")
    assert "CH1_001.tdms" in files_ch1
    assert "CH2_001.tdms" not in files_ch1
    db.close()


def test_export_channel_name_is_file_safe(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    sid = repo.create_session("CH1:Microphone")
    _add_window(repo, sid, "CH1:Microphone", tmp_path, "CH1_multi.tdms", 90.0)
    paths = repo.export_results_csv(tmp_path / "exports")
    path = Path(paths["metrics:CH1:Microphone"])
    assert path.name.startswith("results_CH1_Microphone_")
    assert ":" not in path.name
    db.close()


def test_export_empty_returns_no_files(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    paths = Repository(db).export_results_csv(tmp_path / "exports")
    assert paths == {}
    db.close()


def test_export_manager_runs_in_background(tmp_path: Path) -> None:
    settings = Settings(
        watch_dir=tmp_path / "audio", db_path=tmp_path / "noise.db",
        log_dir=tmp_path / "log", event_dir=tmp_path / "events",
        temp_dir=tmp_path / "temp", trash_dir=tmp_path / "trash",
        export_dir=tmp_path / "exports", retention_mode="debug",
    )
    db = Database(settings.db_path)
    repo = Repository(db)
    session = repo.create_session("CH1")
    _add_window(repo, session, "CH1", tmp_path, "CH1_001.tdms", 94.0)
    manager = ExportManager(repo, settings)

    started = manager.start()
    assert started["state"] in ("running", "done")
    snapshot = manager.wait(timeout=10)
    assert snapshot["state"] == "done"
    assert "metrics:CH1" in snapshot["result"]
    assert Path(snapshot["result"]["metrics:CH1"]).is_file()
    assert manager.snapshot()["state"] == "done"
    db.close()

# -*- coding: utf-8 -*-
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.dsp.event_detector import EventResult
from app.services.event_audio import EventClip
from app.services.retention import RetentionPolicy, RetentionService
from app.storage import Database, Repository
from app.storage.models import JobRow


def _eligible_job(tmp_path: Path):
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    source = tmp_path / "CH1.tdms"
    source.write_bytes(b"0123456789")
    stat = source.stat()
    job = repo.get_or_create_job(
        file_path=str(source), channel="CH1",
        file_size=stat.st_size, file_mtime_ns=stat.st_mtime_ns)
    repo.mark_job(job["id"], "done")
    with db.session_scope() as session:
        row = session.get(JobRow, job["id"])
        row.finished_at = datetime.now(timezone.utc) - timedelta(days=10)
    return db, repo, source


def test_retention_uses_repo_jobs(tmp_path: Path) -> None:
    db, repo, source = _eligible_job(tmp_path)
    jobs = repo.task_jobs_for_retention()
    assert len(jobs) == 1
    policy = RetentionPolicy(mode="production", dry_run=True,
                             trash_dir=tmp_path / "trash")
    report = RetentionService(policy).run(jobs)
    assert report.dry_run is True
    assert source.is_file()
    assert report.candidates == 1

    policy = RetentionPolicy(mode="production", dry_run=False,
                             trash_dir=tmp_path / "trash")
    report = RetentionService(policy).run(jobs)
    assert report.deleted == 1
    for job_id in report.deleted_jobs:
        repo.mark_source_deleted(job_id)
    assert not source.exists()
    db.close()


def _old_event(tmp_path: Path, repo: Repository):
    sid = repo.create_session("CH1")
    now = datetime.now(timezone.utc)
    audio = tmp_path / "audio_events" / "evt-old.wav"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"RIFF-old-event-wav")
    clip = EventClip(
        event_id="evt-old", path=audio,
        event_start_utc=now - timedelta(days=100),
        event_end_utc=now - timedelta(days=100) + timedelta(seconds=1),
        audio_start_utc=now - timedelta(days=100) - timedelta(seconds=5),
        audio_end_utc=now - timedelta(days=100) + timedelta(seconds=10),
        pre_s=5.0, post_s=10.0, severity=50, event_type=2,
        triggers=("laf",), sha256=hashlib.sha256(audio.read_bytes()).hexdigest(),
        sample_rate=48000, audio_bytes=audio.stat().st_size,
        calibrated=True, level_unit="dB SPL")
    repo.insert_event(sid, "CH1", clip, EventResult(event_type=2, severity=50))
    return audio


def test_event_retention_debug_never_deletes(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    audio = _old_event(tmp_path, repo)
    policy = RetentionPolicy(mode="debug", dry_run=False,
                             event_retention_days=30,
                             trash_dir=tmp_path / "trash")
    report = RetentionService(policy).run_events(
        repo.events_for_retention())
    assert report.mode == "debug"
    assert report.candidates == 1
    assert report.deleted == 0
    assert audio.is_file()
    db.close()


def test_event_retention_production_moves_audio(tmp_path: Path) -> None:
    db = Database(tmp_path / "noise.db")
    repo = Repository(db)
    audio = _old_event(tmp_path, repo)
    events = repo.events_for_retention()
    assert len(events) == 1

    dry_policy = RetentionPolicy(mode="production", dry_run=True,
                                 event_retention_days=30,
                                 trash_dir=tmp_path / "trash")
    dry = RetentionService(dry_policy).run_events(events)
    assert dry.candidates == 1
    assert dry.deleted == 0
    assert audio.is_file()

    policy = RetentionPolicy(mode="production", dry_run=False,
                             event_retention_days=30,
                             trash_dir=tmp_path / "trash")
    report = RetentionService(policy).run_events(events)
    assert report.candidates == 1
    assert report.deleted == 1
    assert report.deleted_events == ["evt-old"]
    assert not audio.exists()
    moved = list((tmp_path / "trash").rglob("evt-old.wav"))
    assert len(moved) == 1
    repo.mark_events_audio_trashed(report.deleted_events)
    assert repo.get_event("evt-old")["retention_state"] == "trashed"
    assert repo.events_for_retention() == []
    db.close()

# -*- coding: utf-8 -*-
"""Repository helpers for the field-deployment storage schema."""
from __future__ import annotations

import csv
import json
import math
import re
import uuid
from itertools import chain
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from sqlalchemy import func, select

from app import __version__
from app.domain.energy import Energy
from app.domain.dose import DoseStandard, calculate_dose_increment
from app.domain.kurtosis import (
    DEFAULT_KURTOSIS_LAMBDA, adjust_laeq, kurtosis_from_moments,
)
from app.domain.metrics import Metrics
from app.services.event_audio import EventClip
from app.services.retention import AuditEntry, EventAudioJob, SourceJob
from .database import Database
from .models import (
    AppConfigRow, CalibrationRow, EventReviewAuditRow, EventRow,
    FileResultRow, JobRow, RetentionAuditRow, SessionRow, SystemEventRow,
    TimeHistoryRow,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


_DOSE_STANDARDS = (
    ("dose_niosh", DoseStandard.NIOSH),
    ("dose_osha_pel", DoseStandard.OSHA_PEL),
    ("dose_osha_hca", DoseStandard.OSHA_HCA),
    ("dose_eu_iso", DoseStandard.EU_ISO),
)
_DOSE_FIELDS = tuple(field for field, _ in _DOSE_STANDARDS)
_ADJUSTED_DOSE_FIELDS = tuple(field + "_adjusted" for field in _DOSE_FIELDS)


class Repository:
    def __init__(self, database: Database):
        self.db = database

    # ---------------- runtime configuration ----------------
    def get_app_config(self, key: str) -> dict | None:
        with self.db.session_scope() as db:
            row = db.get(AppConfigRow, key)
            if row is None:
                return None
            try:
                value = json.loads(row.value_json)
            except (TypeError, ValueError):
                return None
            return value if isinstance(value, dict) else None

    def set_app_config(self, key: str, value: dict) -> None:
        now = datetime.now(timezone.utc)
        payload = json.dumps(value, ensure_ascii=False)
        with self.db.session_scope() as db:
            row = db.get(AppConfigRow, key)
            if row is None:
                row = AppConfigRow(key=key, value_json=payload, updated_at=now)
                db.add(row)
            else:
                row.value_json = payload
                row.updated_at = now

    # ---------------- calibrations ----------------
    def add_calibration(self, calibration, name: str,
                        certificate: str | None = None, *,
                        channel: str | None = None,
                        microphone: str | None = None) -> int:
        """Append a revision. Existing sessions retain their original reference."""
        if not name.strip() or (channel is not None and not channel.strip()):
            raise ValueError("empty calibration name or channel")
        if calibration.pa_per_unit <= 0 or not all(map(math.isfinite, (
                calibration.pa_per_unit, calibration.offset_pa, calibration.offset_db))):
            raise ValueError("invalid calibration coefficients")
        with self.db.session_scope() as db:
            # v2 has a UNIQUE constraint on name. Keep it as an internal key.
            row = CalibrationRow(
                name=uuid.uuid4().hex, display_name=name, channel=channel,
                microphone=microphone, created_at=datetime.now(timezone.utc),
                unit=calibration.unit, pa_per_unit=calibration.pa_per_unit,
                offset_pa=calibration.offset_pa, offset_db=calibration.offset_db,
                calibrated=calibration.calibrated, certificate=certificate)
            db.add(row)
            db.flush()
            return int(row.id)

    def calibration_history(self, channel: str | None = None, limit: int = 20) -> list[dict]:
        with self.db.session_scope() as db:
            rows = db.scalars(select(CalibrationRow).where(
                CalibrationRow.channel == channel
            ).order_by(CalibrationRow.id.desc()).limit(limit))
            return [{
                "id": row.id, "name": row.display_name or row.name,
                "channel": row.channel, "microphone": row.microphone, "unit": row.unit,
                "pa_per_unit": row.pa_per_unit, "offset_pa": row.offset_pa,
                "offset_db": row.offset_db, "calibrated": row.calibrated,
                "certificate": row.certificate,
                "created_at": row.created_at.isoformat(),
            } for row in rows]

    def current_calibration(self, channel: str | None = None) -> dict | None:
        rows = self.calibration_history(channel, 1)
        if not rows and channel is not None:
            rows = self.calibration_history(None, 1)
        return rows[0] if rows else None

    # ---------------- sessions ----------------
    def create_session(self, channel: str, profile: str = "NIOSH",
                       device_id: str | None = None,
                       operator: str | None = None,
                       organization: str | None = None,
                       calibration_id: int | None = None,
                       session_id: str | None = None) -> str:
        session_id = session_id or str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            # One active measurement session per channel.  Creating a new
            # session closes the previous running one instead of leaving an
            # orphan that would receive no further data.
            active = db.execute(
                select(SessionRow).where(
                    SessionRow.channel == channel,
                    SessionRow.state == "running",
                    SessionRow.id != session_id,
                )
            ).scalars().all()
            for previous in active:
                previous.state = "stopped"
                previous.end_time_utc = now
            if db.get(SessionRow, session_id) is None:
                db.add(SessionRow(
                    id=session_id, channel=channel, profile=profile,
                    device_id=device_id, operator=operator,
                    organization=organization, calibration_id=calibration_id,
                    start_time_utc=now, state="running", created_at=now,
                ))
        return session_id

    def get_or_create_session(self, channel: str,
                              profile: str = "NIOSH",
                              calibration_id: int | None = None) -> str:
        with self.db.session_scope() as db:
            row = db.execute(
                select(SessionRow).where(
                    SessionRow.channel == channel,
                    SessionRow.state == "running",
                ).order_by(SessionRow.start_time_utc.desc())
            ).scalars().first()
            if row is not None:
                if row.calibration_id == calibration_id:
                    return row.id
                row.state = "stopped"
                row.end_time_utc = datetime.now(timezone.utc)
        return self.create_session(channel=channel, profile=profile,
                                   calibration_id=calibration_id)

    def close_session(self, session_id: str, total_duration_s: float = 0.0) -> None:
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            row = db.get(SessionRow, session_id)
            if row is not None:
                row.state = "stopped"
                row.end_time_utc = now
                row.total_duration_s = float(total_duration_s)

    def close_running_sessions(self) -> int:
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            rows = db.execute(
                select(SessionRow).where(SessionRow.state == "running")
            ).scalars().all()
            for row in rows:
                row.state = "stopped"
                row.end_time_utc = now
            return len(rows)

    def current_session(self, channel: str | None = None) -> dict | None:
        with self.db.session_scope() as db:
            stmt = select(SessionRow).where(SessionRow.state == "running")
            if channel:
                stmt = stmt.where(SessionRow.channel == channel)
            row = db.execute(
                stmt.order_by(SessionRow.start_time_utc.desc())
            ).scalars().first()
            return self._session_dict(row) if row else None

    def list_sessions(self, limit: int = 50, offset: int = 0,
                      started_since: datetime | None = None) -> list[dict]:
        with self.db.session_scope() as db:
            stmt = select(SessionRow)
            if started_since is not None:
                stmt = stmt.where(
                    SessionRow.start_time_utc >= started_since)
            rows = db.execute(
                stmt.order_by(SessionRow.start_time_utc.desc())
                .offset(offset).limit(limit)
            ).scalars().all()
            return [self._session_dict(r) for r in rows]

    @staticmethod
    def _session_dict(row: SessionRow) -> dict:
        return {
            "id": row.id,
            "session_id": row.id,
            "channel": row.channel,
            "profile_name": row.profile,
            "profile": row.profile,
            "device_id": row.device_id,
            "operator": row.operator,
            "organization": row.organization,
            "calibration_id": row.calibration_id,
            "start_time": row.start_time_utc.isoformat() if row.start_time_utc else None,
            "end_time": row.end_time_utc.isoformat() if row.end_time_utc else None,
            "state": row.state,
            "total_duration_s": row.total_duration_s,
        }

    # ---------------- jobs ----------------
    def get_or_create_job(self, file_path: str, channel: str,
                          file_size: int, file_mtime_ns: int,
                          session_id: str | None = None) -> dict:
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            row = db.execute(
                select(JobRow).where(
                    JobRow.file_path == str(file_path),
                    JobRow.channel == channel,
                    JobRow.file_size == int(file_size),
                    JobRow.file_mtime_ns == int(file_mtime_ns),
                )
            ).scalars().first()
            if row is None:
                row = JobRow(
                    id=str(uuid.uuid4()), file_path=str(file_path),
                    channel=channel, file_size=int(file_size),
                    file_mtime_ns=int(file_mtime_ns), session_id=session_id,
                    status="pending", created_at=now,
                )
                db.add(row)
            return self._job_dict(row)

    @staticmethod
    def _job_dict(row: JobRow) -> dict:
        return {
            "id": row.id, "file_path": row.file_path, "channel": row.channel,
            "file_size": row.file_size, "file_mtime_ns": row.file_mtime_ns,
            "session_id": row.session_id, "status": row.status,
            "attempts": row.attempts, "last_error": row.last_error,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            "source_retained": row.source_retained,
        }

    def list_jobs(self, status: str | None = None,
                  limit: int = 100) -> list[dict]:
        with self.db.session_scope() as db:
            stmt = select(JobRow)
            if status:
                stmt = stmt.where(JobRow.status == status)
            rows = db.execute(
                stmt.order_by(JobRow.created_at.desc()).limit(limit)
            ).scalars().all()
            return [self._job_dict(row) for row in rows]

    def job_file_paths(self, statuses: tuple[str, ...], *,
                       channel: str | None = None, calibration_only: bool = False) -> list[str]:
        if not statuses:
            return []
        with self.db.session_scope() as db:
            stmt = select(JobRow.file_path).where(JobRow.status.in_(statuses))
            if channel is not None:
                stmt = stmt.where(JobRow.channel == channel)
            if calibration_only:
                stmt = stmt.where(JobRow.last_error.startswith("calibration required"))
            rows = db.scalars(stmt.distinct()).all()
            return [str(row) for row in rows]

    def mark_job(self, job_id: str, status: str, error: str | None = None) -> None:
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            row = db.get(JobRow, job_id)
            if row is None:
                return
            row.status = status
            row.last_error = error
            if status == "running":
                row.started_at = now
                row.finished_at = None
                row.attempts = int(row.attempts or 0) + 1
            elif status == "pending":
                row.finished_at = None
            if status in ("done", "failed", "quarantined"):
                row.finished_at = now
            if status == "failed":
                row.attempts = int(row.attempts or 0)

    def task_jobs_for_retention(self) -> list[SourceJob]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(JobRow).where(JobRow.status == "done")
            ).scalars().all()
            result: list[SourceJob] = []
            for row in rows:
                count = db.execute(
                    select(func.count(EventRow.id)).where(
                        EventRow.session_id == row.session_id,
                        EventRow.channel == row.channel,
                    )
                ).scalar_one()
                verified = True
                if count:
                    bad = db.execute(
                        select(func.count(EventRow.id)).where(
                            EventRow.session_id == row.session_id,
                            EventRow.channel == row.channel,
                            (EventRow.audio_sha256.is_(None))
                            | (EventRow.audio_sha256 == ""),
                        )
                    ).scalar_one()
                    verified = int(bad) == 0
                active = db.execute(
                    select(func.count(EventRow.id)).where(
                        EventRow.session_id == row.session_id,
                        EventRow.channel == row.channel,
                        EventRow.retention_state == "active",
                    )
                ).scalar_one()
                result.append(SourceJob(
                    id=row.id, file_path=Path(row.file_path),
                    file_size=row.file_size, file_mtime_ns=row.file_mtime_ns,
                    finished_at=row.finished_at or row.created_at,
                    status=row.status, has_events=bool(count),
                    event_audio_verified=verified, active_event=bool(active),
                ))
            return result

    def events_for_retention(self) -> list[EventAudioJob]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(EventRow).where(
                    EventRow.audio_path.is_not(None),
                    (EventRow.retention_state.is_(None)
                     | EventRow.retention_state.notin_(
                         ("trashed", "deleted"))),
                )
            ).scalars().all()
            result: list[EventAudioJob] = []
            for row in rows:
                if not row.audio_path or row.start_time_utc is None:
                    continue
                result.append(EventAudioJob(
                    event_id=row.event_id,
                    audio_path=Path(row.audio_path),
                    event_start_utc=row.start_time_utc,
                    retention_state=row.retention_state or "retained",
                    audio_bytes=int(row.audio_bytes or 0),
                ))
            return result

    def mark_events_audio_trashed(self, event_ids: list[str]) -> None:
        if not event_ids:
            return
        with self.db.session_scope() as db:
            rows = db.execute(
                select(EventRow).where(EventRow.event_id.in_(event_ids))
            ).scalars().all()
            for row in rows:
                row.retention_state = "trashed"

    def mark_source_deleted(self, job_id: str) -> None:
        with self.db.session_scope() as db:
            row = db.get(JobRow, job_id)
            if row is not None:
                row.source_retained = False
                row.source_deleted_at = datetime.now(timezone.utc)

    # ---------------- export ----------------
    @staticmethod
    def _safe_channel_name(channel: str | None) -> str:
        """File-name-safe channel label (``CH1:Microphone`` -> ``CH1_Microphone``)."""
        text = (channel or "unknown").strip() or "unknown"
        return re.sub(r"[^0-9A-Za-z._-]+", "_", text).strip("_") or "unknown"

    def export_results_csv(self, export_dir: Path,
                           limit: int = 200000) -> dict[str, str]:
        """Export all records, splitting each channel into bounded CSV parts."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        export_dir = Path(export_dir)
        export_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        paths: dict[str, str] = {}
        manifest = []
        labels: dict[str, str] = {}
        used = set()

        def label(channel):
            if channel not in labels:
                base = self._safe_channel_name(channel)[:80]
                name = base
                suffix = 1
                while name.casefold() in used:
                    suffix += 1
                    name = f"{base}_{suffix}"
                labels[channel] = name
                used.add(name.casefold())
            return labels[channel]

        def write_parts(kind, key, header, rows):
            # Input sorted by channel. Only one file and one DB batch in memory.
            handle = None
            previous = None
            channel_idx = header.index("channel")
            date_idx = header.index("timestamp_utc" if kind == "results" else "start_time_utc")
            try:
                for row in rows:
                    channel = str(row[channel_idx] or "unknown")
                    if channel != previous:
                        previous, count = channel, 0
                    if count % limit == 0:
                        if handle:
                            handle.close()
                        part = count // limit + 1
                        suffix = f"_part{part:03d}" if part > 1 else ""
                        path = export_dir / f"{kind}_{label(channel)}_{stamp}{suffix}.csv"
                        handle = path.open("x", encoding="utf-8-sig", newline="")
                        writer = csv.writer(handle)
                        writer.writerow(header)
                        prefix = key if part == 1 else f"{key}_part{part}"
                        paths[f"{prefix}:{channel}"] = str(path)
                        entry = {"file": path.name, "kind": key, "channel": channel,
                                 "rows": 0, "first_utc": row[date_idx]}
                        manifest.append(entry)
                    writer.writerow(row)
                    entry["last_utc"] = row[date_idx]
                    entry["rows"] += 1
                    count += 1
            finally:
                if handle:
                    handle.close()

        with self.db.session_scope() as db:
            # Python 3.11 sqlite3 does not BEGIN on SELECT by default. Keep
            # the same WAL snapshot across counts and all three exports.
            db.connection().exec_driver_sql("BEGIN")
            expected = {key: db.scalar(select(func.count()).select_from(model))
                        for key, model in (("metrics", TimeHistoryRow),
                                           ("events", EventRow),
                                           ("file_results", FileResultRow))}
            # Keep existing JSON text. Decoding and re-encoding every band
            # and moment dominates the cost of large exports.
            table = TimeHistoryRow.__table__
            columns = list(table.columns)
            header = [col.name.removesuffix("_json") for col in columns]
            dates = [header.index(k) for k in ("timestamp_utc", "recorded_at")]
            json_cols = [i for i, c in enumerate(columns) if c.name.endswith("_json")]

            def metrics():
                stmt = select(table).order_by(table.c.channel, table.c.timestamp_utc,
                                               table.c.id)
                for row in db.execute(stmt.execution_options(yield_per=1000)):
                    fields = list(row)
                    for i in dates:
                        if fields[i] is not None:
                            fields[i] = fields[i].isoformat()
                    for i in json_cols:
                        fields[i] = fields[i] or "{}"
                    yield fields

            write_parts("results", "metrics", header, metrics())
            for kind, model, by, mapper, json_key in (
                ("file_results", FileResultRow, FileResultRow.created_at,
                 self._file_result_dict, "calibration"),
                ("events", EventRow, EventRow.start_time_utc,
                 self._event_dict, "trigger_flags"),
            ):
                stmt = select(model).order_by(model.channel, by, model.id)
                items = map(mapper, db.scalars(stmt.execution_options(yield_per=1000)))
                first = next(items, None)
                if first is None:
                    continue

                def records():
                    for item in chain((first,), items):
                        item[json_key] = _json(item.get(json_key))
                        yield list(item.values())

                write_parts(kind, kind, list(first), records())
        if manifest:
            actual = {key: sum(r["rows"] for r in manifest if r["kind"] == key)
                      for key in expected}
            if actual != expected:
                raise RuntimeError(f"incomplete export: {actual} vs {expected}")
            report = export_dir / f"manifest_{stamp}.json"
            report.write_text(json.dumps({
                "export_version": __version__, "expected": expected, "actual": actual,
                "files": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
            paths["manifest"] = str(report)
        return paths

    # ---------------- file results ----------------
    def get_or_create_file_result(self, file_path: str, channel: str,
                                  file_size: int, file_mtime_ns: int,
                                  job_id: str | None = None,
                                  session_id: str | None = None) -> int:
        now = datetime.now(timezone.utc)
        path = Path(file_path)
        with self.db.session_scope() as db:
            row = db.execute(
                select(FileResultRow).where(
                    FileResultRow.file_path == str(path),
                    FileResultRow.channel == channel,
                    FileResultRow.file_size == int(file_size),
                    FileResultRow.file_mtime_ns == int(file_mtime_ns),
                )
            ).scalars().first()
            if row is None:
                row = FileResultRow(
                    file_path=str(path), file_name=path.name,
                    file_size=int(file_size), file_mtime_ns=int(file_mtime_ns),
                    channel=channel, job_id=job_id, session_id=session_id,
                    status="pending", created_at=now, updated_at=now,
                )
                db.add(row)
            else:
                row.job_id = job_id or row.job_id
                row.session_id = session_id or row.session_id
                row.updated_at = now
            db.flush()
            return int(row.id)

    def finalize_file_result(self, file_result_id: int, metrics, status: str = "done",
                             error: str | None = None, event_count: int = 0,
                             sample_rate: int | None = None,
                             calibration: dict | None = None) -> None:
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            row = db.get(FileResultRow, file_result_id)
            if row is None:
                return
            row.status = status
            row.error = error
            row.updated_at = now
            row.processor_version = __version__
            if calibration is not None:
                row.calibration_json = _json(calibration)
            if metrics is not None:
                row.start_time_utc = metrics.timestamp_utc
                row.end_time_utc = (metrics.timestamp_utc
                                    + timedelta(
                                        seconds=float(metrics.duration_s)))
                row.duration_s = float(metrics.duration_s)
                row.laeq = metrics.laeq
                row.lceq = metrics.lceq
                row.lzeq = metrics.lzeq
                row.laf = metrics.laf
                row.las = metrics.las
                row.lcf = metrics.lcf
                row.lcs = metrics.lcs
                row.lafmax = metrics.lafmax
                row.lasmax = metrics.lasmax
                row.lcsmax = metrics.lcsmax
                row.lzpeak = metrics.lzpeak
                row.lcpeak = metrics.lcpeak
                row.lapeak = metrics.lapeak
                row.dose_niosh = metrics.dose_frac_niosh * 100.0
                row.dose_osha_pel = metrics.dose_frac_osha_pel * 100.0
                row.dose_osha_hca = metrics.dose_frac_osha_hca * 100.0
                row.dose_eu_iso = metrics.dose_frac_eu_iso * 100.0
                row.calibrated = metrics.calibrated
                row.level_unit = metrics.level_unit
            if sample_rate:
                row.sample_rate = int(sample_rate)
            row.event_count = int(event_count)

    def update_file_result_counts(self, file_result_id: int,
                                  overload_count: int,
                                  invalid_ratio: float) -> None:
        with self.db.session_scope() as db:
            row = db.get(FileResultRow, file_result_id)
            if row is not None:
                row.overload_count = int(overload_count)
                row.invalid_ratio = float(invalid_ratio)
                row.updated_at = datetime.now(timezone.utc)

    def list_file_results(self, channel: str | None = None,
                          status: str | None = None,
                          limit: int = 100, offset: int = 0,
                          created_since: datetime | None = None) -> list[dict]:
        with self.db.session_scope() as db:
            stmt = select(FileResultRow)
            if created_since is not None:
                stmt = stmt.where(FileResultRow.created_at >= created_since)
            if channel:
                stmt = stmt.where(FileResultRow.channel == channel)
            if status:
                stmt = stmt.where(FileResultRow.status == status)
            rows = db.execute(
                stmt.order_by(FileResultRow.created_at.desc())
                .offset(offset).limit(limit)
            ).scalars().all()
            return [self._file_result_dict(row) for row in rows]

    def count_file_results(self, channel: str | None = None,
                           status: str | None = None,
                           created_since: datetime | None = None) -> int:
        with self.db.session_scope() as db:
            stmt = select(func.count(FileResultRow.id))
            if created_since is not None:
                stmt = stmt.where(FileResultRow.created_at >= created_since)
            if channel:
                stmt = stmt.where(FileResultRow.channel == channel)
            if status:
                stmt = stmt.where(FileResultRow.status == status)
            return int(db.execute(stmt).scalar_one())

    def get_file_result(self, file_result_id: int) -> dict | None:
        with self.db.session_scope() as db:
            row = db.get(FileResultRow, file_result_id)
            return self._file_result_dict(row) if row else None

    def file_result_metrics(self, file_result_id: int,
                            limit: int = 5000) -> list[dict]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(TimeHistoryRow).where(
                    TimeHistoryRow.file_result_id == file_result_id)
                .order_by(TimeHistoryRow.timestamp_utc.asc(), TimeHistoryRow.id.asc()).limit(limit)
            ).scalars().all()
            return self._dedupe_metrics(
                [self._metric_dict(row) for row in rows])

    def file_result_events(self, file_result_id: int) -> list[dict]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(EventRow).where(
                    EventRow.file_result_id == file_result_id)
                .order_by(EventRow.start_time_utc.asc())
            ).scalars().all()
            return [self._event_dict(row) for row in rows]

    @staticmethod
    def _file_result_dict(row: FileResultRow) -> dict:
        return {
            "id": row.id, "file_path": row.file_path,
            "file_name": row.file_name, "file_size": row.file_size,
            "file_mtime_ns": row.file_mtime_ns, "sha256": row.sha256,
            "channel": row.channel, "device_id": row.device_id,
            "job_id": row.job_id, "session_id": row.session_id,
            "start_time_utc": (row.start_time_utc.isoformat()
                               if row.start_time_utc else None),
            "end_time_utc": (row.end_time_utc.isoformat()
                             if row.end_time_utc else None),
            "duration_s": row.duration_s, "sample_rate": row.sample_rate,
            "calibrated": row.calibrated, "level_unit": row.level_unit,
            "laeq": row.laeq, "lceq": row.lceq, "lzeq": row.lzeq,
            "laf": row.laf, "las": row.las, "lcf": row.lcf, "lcs": row.lcs,
            "lafmax": row.lafmax, "lasmax": row.lasmax, "lcsmax": row.lcsmax,
            "lzpeak": row.lzpeak, "lcpeak": row.lcpeak, "lapeak": row.lapeak,
            "dose_niosh": row.dose_niosh, "dose_osha_pel": row.dose_osha_pel,
            "dose_osha_hca": row.dose_osha_hca, "dose_eu_iso": row.dose_eu_iso,
            "event_count": row.event_count, "overload_count": row.overload_count,
            "invalid_ratio": row.invalid_ratio, "status": row.status,
            "calibration": json.loads(row.calibration_json or "null"),
            "error": row.error, "processor_version": row.processor_version,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }

    # ---------------- time history ----------------
    def insert_time_history(self, session_id: str, metrics: Metrics,
                            file_result_id: int | None = None) -> int:
        row = TimeHistoryRow(
            session_id=session_id,
            file_result_id=file_result_id,
            channel=metrics.channel,
            timestamp_utc=metrics.timestamp_utc,
            recorded_at=datetime.now(timezone.utc),
            duration_s=metrics.duration_s,
            laeq=metrics.laeq, lceq=metrics.lceq, lzeq=metrics.lzeq,
            laf=metrics.laf, las=metrics.las, lcf=metrics.lcf, lcs=metrics.lcs,
            lafmax=metrics.lafmax, lasmax=metrics.lasmax, lcsmax=metrics.lcsmax,
            lzpeak=metrics.lzpeak, lcpeak=metrics.lcpeak, lapeak=metrics.lapeak,
            dose_niosh=metrics.dose_frac_niosh * 100.0,
            dose_osha_pel=metrics.dose_frac_osha_pel * 100.0,
            dose_osha_hca=metrics.dose_frac_osha_hca * 100.0,
            dose_eu_iso=metrics.dose_frac_eu_iso * 100.0,
            overload=metrics.overload, underrange=metrics.underrange,
            wearing=metrics.wearing, valid=metrics.valid,
            artifact=metrics.artifact, event_type=metrics.event_type,
            event_severity=metrics.event_severity,
            kurtosis_total=metrics.kurtosis_total,
            kurtosis_a=metrics.kurtosis_a, kurtosis_c=metrics.kurtosis_c,
            beta_kurtosis=metrics.beta_kurtosis,
            n_samples=metrics.n_samples, s1=metrics.s1, s2=metrics.s2,
            s3=metrics.s3, s4=metrics.s4,
            energy_seconds_json=_json(metrics.energy_seconds),
            calibration_id=metrics.calibration_id,
            freq_spl_json=_json({
                name: value for name, value in zip(
                    ("63Hz", "125Hz", "250Hz", "500Hz", "1kHz",
                     "2kHz", "4kHz", "8kHz", "16kHz"), metrics.freq_spl)
            }),
            freq_moments_json=_json({
                name: moments.as_list() for name, moments in zip(
                    ("63Hz", "125Hz", "250Hz", "500Hz", "1kHz",
                     "2kHz", "4kHz", "8kHz", "16kHz"), metrics.freq_moments)
            }),
            calibrated=metrics.calibrated, level_unit=metrics.level_unit,
        )
        with self.db.session_scope() as db:
            if file_result_id is not None:
                # A failed file is retried with the same file_result_id.  Update
                # its existing window instead of appending a duplicate row.
                existing = db.execute(
                    select(TimeHistoryRow).where(
                        TimeHistoryRow.file_result_id == file_result_id,
                        TimeHistoryRow.timestamp_utc == metrics.timestamp_utc,
                    )
                ).scalars().first()
                if existing is not None:
                    for column in TimeHistoryRow.__table__.columns:
                        if column.name != "id":
                            setattr(existing, column.name,
                                    getattr(row, column.name))
                    db.flush()
                    return int(existing.id)
            db.add(row)
            db.flush()
            return int(row.id)

    def list_channels(self) -> list[str]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(TimeHistoryRow.channel).distinct()
            ).scalars().all()
            return sorted(str(r) for r in rows if r)

    def latest_time_history(self, channel: str,
                            recorded_since: datetime | None = None,
                            session_id: str | None = None) -> dict | None:
        with self.db.session_scope() as db:
            stmt = select(TimeHistoryRow).where(
                TimeHistoryRow.channel == channel)
            if recorded_since is not None:
                stmt = stmt.where(
                    TimeHistoryRow.recorded_at >= recorded_since)
            if session_id is not None:
                stmt = stmt.where(TimeHistoryRow.session_id == session_id)
            row = db.execute(
                stmt.order_by(TimeHistoryRow.timestamp_utc.desc(), TimeHistoryRow.id.desc()).limit(1)
            ).scalars().first()
            return self._metric_dict(row) if row else None

    def list_time_history(self, channel: str,
                          start: datetime | None = None,
                          end: datetime | None = None,
                          limit: int = 1000, offset: int = 0,
                          session_id: str | None = None,
                          recorded_since: datetime | None = None) -> list[dict]:
        with self.db.session_scope() as db:
            stmt = select(TimeHistoryRow).where(TimeHistoryRow.channel == channel)
            if recorded_since is not None:
                stmt = stmt.where(
                    TimeHistoryRow.recorded_at >= recorded_since)
            if session_id is not None:
                stmt = stmt.where(TimeHistoryRow.session_id == session_id)
            if start is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc >= start)
            if end is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc <= end)
            rows = db.execute(
                stmt.order_by(TimeHistoryRow.timestamp_utc.asc(), TimeHistoryRow.id.asc())
                .offset(offset).limit(limit)
            ).scalars().all()
            return self._dedupe_metrics([self._metric_dict(r) for r in rows])

    def iter_time_history(self, channel: str,
                          start: datetime | None = None,
                          end: datetime | None = None,
                          session_id: str | None = None,
                          recorded_since: datetime | None = None
                          ) -> Iterator[dict]:
        """Stream distinct time windows without loading a large range at once."""
        with self.db.session_scope() as db:
            stmt = select(TimeHistoryRow).where(TimeHistoryRow.channel == channel)
            if recorded_since is not None:
                stmt = stmt.where(TimeHistoryRow.recorded_at >= recorded_since)
            if session_id is not None:
                stmt = stmt.where(TimeHistoryRow.session_id == session_id)
            if start is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc >= start)
            if end is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc <= end)
            stmt = stmt.order_by(TimeHistoryRow.timestamp_utc.asc(), TimeHistoryRow.id.asc())
            rows = db.execute(
                stmt.execution_options(yield_per=1000)).scalars()
            seen: set[tuple] = set()
            previous = None
            for row in rows:
                if row.timestamp_utc != previous:
                    seen.clear()
                    previous = row.timestamp_utc
                key = (row.file_result_id, row.timestamp_utc)
                if key in seen:
                    continue
                seen.add(key)
                yield self._metric_dict(row)

    def list_recent_time_history(self, channel: str, limit: int = 500,
                                 session_id: str | None = None,
                                 recorded_since: datetime | None = None
                                 ) -> list[dict]:
        """Return the newest ``limit`` windows in chronological order."""
        with self.db.session_scope() as db:
            stmt = select(TimeHistoryRow).where(TimeHistoryRow.channel == channel)
            if recorded_since is not None:
                stmt = stmt.where(TimeHistoryRow.recorded_at >= recorded_since)
            if session_id is not None:
                stmt = stmt.where(TimeHistoryRow.session_id == session_id)
            rows = db.execute(
                stmt.order_by(TimeHistoryRow.timestamp_utc.desc(), TimeHistoryRow.id.desc()).limit(limit)
            ).scalars().all()
            rows.reverse()
            return self._dedupe_metrics([self._metric_dict(r) for r in rows])

    def count_time_history(self, channel: str,
                           start: datetime | None = None,
                           end: datetime | None = None,
                           session_id: str | None = None,
                           recorded_since: datetime | None = None) -> int:
        with self.db.session_scope() as db:
            stmt = select(func.count(TimeHistoryRow.id)).where(
                TimeHistoryRow.channel == channel)
            if recorded_since is not None:
                stmt = stmt.where(
                    TimeHistoryRow.recorded_at >= recorded_since)
            if session_id is not None:
                stmt = stmt.where(TimeHistoryRow.session_id == session_id)
            if start is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc >= start)
            if end is not None:
                stmt = stmt.where(TimeHistoryRow.timestamp_utc <= end)
            return int(db.execute(stmt).scalar_one())

    @staticmethod
    def aggregate_minutes(
            rows: Iterable[dict],
            kurtosis_lambda: float = DEFAULT_KURTOSIS_LAMBDA) -> list[dict]:
        """Group streaming 10 s API rows into energy-correct minute rows.

        Only one accumulator per minute is kept, so a caller can pass a
        generator over a multi-day range without loading every raw row.
        """
        buckets: dict[tuple, dict[str, Any]] = {}
        for row in rows:
            try:
                stamp = datetime.fromisoformat(row["timestamp_utc"])
                key = stamp.replace(second=0, microsecond=0).isoformat()
            except (KeyError, TypeError, ValueError):
                continue
            # Never average different pressure references or calibration revisions.
            key = (key, str(row.get("channel")), str(row.get("level_unit")),
                   str(row.get("calibrated")), str(row.get("calibration_id")))
            bucket = buckets.get(key)
            if bucket is None:
                bucket = {
                    "first": dict(row),
                    "coverage": [],
                    "duration": 0.0,
                    "energy": {name: Energy() for name in
                               ("laeq", "lceq", "lzeq")},
                    "peaks": {name: None for name in
                              ("lafmax", "lasmax", "lcsmax", "lzpeak",
                               "lcpeak", "lapeak")},
                    "instant": {},
                    "doses": {name: 0.0 for name in
                              ("dose_niosh", "dose_osha_pel",
                               "dose_osha_hca", "dose_eu_iso")},
                    "freq": {},
                    "n_samples": 0,
                    "moments": {name: 0.0 for name in
                                ("s1", "s2", "s3", "s4")},
                    "any": {name: False for name in
                            ("overload", "underrange", "artifact")},
                    "all": {name: True for name in
                            ("wearing", "valid", "calibrated")},
                    "event_type": 0,
                    "event_severity": 0,
                }
                buckets[key] = bucket
            weight = float(row.get("duration_s") or 0.0)
            bucket["duration"] += weight
            bucket["coverage"].append((stamp.second, stamp.microsecond, weight))
            measured = row.get("energy_seconds") or {}
            if not measured and row.get("valid") is False:
                weight = 0.0
            for name, acc in bucket["energy"].items():
                acc.add(row.get(name), weight, measured=measured.get(name))
            for name in bucket["peaks"]:
                value = row.get(name)
                if value is not None:
                    current = bucket["peaks"][name]
                    if current is None or float(value) > current:
                        bucket["peaks"][name] = float(value)
            for name in ("laf", "las", "lcf", "lcs"):
                bucket["instant"][name] = row.get(name)
            for name in bucket["doses"]:
                bucket["doses"][name] += float(row.get(name) or 0.0)
            for name, value in (row.get("freq_spl") or {}).items():
                if name not in bucket["freq"]:
                    bucket["freq"][name] = Energy()
                bucket["freq"][name].add(value, weight, measured=measured.get(name))
            bucket["n_samples"] += int(row.get("n_samples") or 0)
            for name in bucket["moments"]:
                bucket["moments"][name] += float(row.get(name) or 0.0)
            for name in bucket["any"]:
                bucket["any"][name] = (
                    bucket["any"][name] or bool(row.get(name)))
            for name in bucket["all"]:
                bucket["all"][name] = (
                    bucket["all"][name] and bool(row.get(name)))
            bucket["event_type"] = max(
                bucket["event_type"], int(row.get("event_type") or 0))
            bucket["event_severity"] = max(
                bucket["event_severity"],
                int(row.get("event_severity") or 0))
        output: list[dict] = []
        for key in sorted(buckets):
            bucket = buckets[key]
            item = bucket["first"]
            item["timestamp_utc"] = key[0]
            item["duration_s"] = bucket["duration"]
            item["coverage"] = bucket["coverage"]
            item["energy_seconds"] = {
                name: acc.seconds for group in ("energy", "freq")
                for name, acc in bucket[group].items()}
            for name, acc in bucket["energy"].items():
                item[name] = acc.level
            for name, value in bucket["peaks"].items():
                item[name] = value
            for name, value in bucket["instant"].items():
                item[name] = value
            for name, value in bucket["doses"].items():
                item[name] = value
            item["freq_spl"] = {
                name: acc.level for name, acc in bucket["freq"].items()}
            item["n_samples"] = bucket["n_samples"]
            for name, value in bucket["moments"].items():
                item[name] = value
            for name, value in bucket["any"].items():
                item[name] = value
            for name, value in bucket["all"].items():
                item[name] = value
            item["event_type"] = bucket["event_type"]
            item["event_severity"] = bucket["event_severity"]

            beta = kurtosis_from_moments(
                bucket["n_samples"],
                bucket["moments"]["s1"], bucket["moments"]["s2"],
                bucket["moments"]["s3"], bucket["moments"]["s4"])
            item["beta_kurtosis"] = beta
            item["kurtosis_total"] = beta
            adjusted, adjustment, applied = adjust_laeq(
                item.get("laeq"), beta, kurtosis_lambda)
            item["laeq_adjusted"] = adjusted
            item["kurtosis_adjustment_db"] = adjustment
            item["kurtosis_adjustment_applied"] = applied

            duration = item["energy_seconds"]["laeq"]
            for field, standard in _DOSE_STANDARDS:
                adjusted_field = field + "_adjusted"
                if (adjusted is not None and item.get("calibrated")
                        and duration > 0):
                    item[adjusted_field] = calculate_dose_increment(
                        adjusted, duration, standard)
                else:
                    item[adjusted_field] = None
            output.append(item)

        cumulative = {field: 0.0 for field in _DOSE_FIELDS}
        cumulative_adjusted: dict[str, float | None] = {
            field: None for field in _ADJUSTED_DOSE_FIELDS}
        for item in output:
            for field in _DOSE_FIELDS:
                value = item.get(field)
                if value is not None:
                    cumulative[field] += float(value)
                item["cumulative_" + field] = cumulative[field]
            for field in _ADJUSTED_DOSE_FIELDS:
                value = item.get(field)
                if value is not None:
                    if cumulative_adjusted[field] is None:
                        cumulative_adjusted[field] = 0.0
                    cumulative_adjusted[field] += float(value)
                item["cumulative_" + field] = cumulative_adjusted[field]
        return output

    @staticmethod
    def _dedupe_metrics(rows: list[dict]) -> list[dict]:
        """Reprocessing may append identical time windows; keep the newest.

        Different file results at the same wall-clock timestamp are kept
        separate because they represent different input files/channels.
        """
        index: dict[tuple, int] = {}
        result: list[dict] = []
        for row in rows:
            key = (row.get("file_result_id"), row.get("timestamp_utc"))
            if key in index:
                result[index[key]] = row
            else:
                index[key] = len(result)
                result.append(row)
        return result

    @staticmethod
    def _metric_dict(row: TimeHistoryRow) -> dict:
        return {
            "id": row.id,
            "session_id": row.session_id,
            "file_result_id": row.file_result_id,
            "channel": row.channel,
            "timestamp_utc": row.timestamp_utc.isoformat(),
            "recorded_at": (row.recorded_at.isoformat()
                            if row.recorded_at else None),
            "duration_s": row.duration_s,
            "laeq": row.laeq, "lceq": row.lceq, "lzeq": row.lzeq,
            "laf": row.laf, "las": row.las, "lcf": row.lcf, "lcs": row.lcs,
            "lafmax": row.lafmax, "lasmax": row.lasmax, "lcsmax": row.lcsmax,
            "lzpeak": row.lzpeak, "lcpeak": row.lcpeak, "lapeak": row.lapeak,
            "dose_niosh": row.dose_niosh, "dose_osha_pel": row.dose_osha_pel,
            "dose_osha_hca": row.dose_osha_hca, "dose_eu_iso": row.dose_eu_iso,
            "overload": row.overload, "underrange": row.underrange,
            "wearing": row.wearing, "valid": row.valid, "artifact": row.artifact,
            "event_type": row.event_type, "event_severity": row.event_severity,
            "kurtosis_total": row.kurtosis_total, "kurtosis_a": row.kurtosis_a,
            "kurtosis_c": row.kurtosis_c, "beta_kurtosis": row.beta_kurtosis,
            "n_samples": row.n_samples, "s1": row.s1, "s2": row.s2,
            "s3": row.s3, "s4": row.s4,
            "calibration_id": row.calibration_id,
            "energy_seconds": json.loads(row.energy_seconds_json or "{}"),
            "freq_spl": json.loads(row.freq_spl_json) if row.freq_spl_json else {},
            "freq_moments": json.loads(row.freq_moments_json) if row.freq_moments_json else {},
            "calibrated": row.calibrated, "level_unit": row.level_unit,
        }

    # ---------------- events ----------------
    def insert_event(self, session_id: str, channel: str, clip: EventClip,
                     result=None, file_result_id: int | None = None) -> int:
        payload = clip.to_dict()
        row = EventRow(
            event_id=clip.event_id, session_id=session_id,
            file_result_id=file_result_id, channel=channel,
            category="acoustic", event_type=clip.event_type,
            severity=clip.severity,
            start_time_utc=clip.event_start_utc,
            end_time_utc=clip.event_end_utc,
            duration_s=(clip.event_end_utc - clip.event_start_utc).total_seconds(),
            trigger_flags_json=_json(list(clip.triggers)),
            audio_start_utc=clip.audio_start_utc,
            audio_end_utc=clip.audio_end_utc,
            audio_path=str(clip.path), audio_sha256=clip.sha256,
            audio_bytes=clip.audio_bytes, retention_state="retained",
            metadata_json=_json({
                "pre_s": clip.pre_s, "post_s": clip.post_s,
                "calibrated": clip.calibrated, "level_unit": clip.level_unit,
                "sample_rate": clip.sample_rate, "payload": payload,
            }),
            created_at=datetime.now(timezone.utc),
        )
        if result is not None:
            row.laf_db = getattr(result, "laf_db", None)
            row.las_db = getattr(result, "las_db", None)
            row.impulse_db = getattr(result, "impulse_db", None)
            row.rise_db = getattr(result, "rise_db", None)
            row.background_delta_db = getattr(result, "background_delta_db", None)
        with self.db.session_scope() as db:
            db.add(row)
            db.flush()
            return int(row.id)

    def get_event(self, event_id: str) -> dict | None:
        with self.db.session_scope() as db:
            row = db.execute(
                select(EventRow).where(EventRow.event_id == event_id)
            ).scalars().first()
            return self._event_dict(row) if row else None

    def list_events(self, session_id: str | None = None,
                    channel: str | None = None,
                    limit: int = 100, offset: int = 0) -> list[dict]:
        with self.db.session_scope() as db:
            stmt = select(EventRow)
            if session_id:
                stmt = stmt.where(EventRow.session_id == session_id)
            if channel:
                stmt = stmt.where(EventRow.channel == channel)
            rows = db.execute(
                stmt.order_by(EventRow.start_time_utc.desc(), EventRow.id.desc())
                .offset(offset).limit(limit)
            ).scalars().all()
            return [self._event_dict(r) for r in rows]

    @staticmethod
    def _event_dict(row: EventRow) -> dict:
        return {
            "id": row.id, "event_id": row.event_id,
            "session_id": row.session_id,
            "file_result_id": row.file_result_id, "channel": row.channel,
            "category": row.category, "event_type": row.event_type,
            "severity": row.severity,
            "start_time_utc": row.start_time_utc.isoformat(),
            "end_time_utc": row.end_time_utc.isoformat() if row.end_time_utc else None,
            "duration_s": row.duration_s,
            "trigger_flags": json.loads(row.trigger_flags_json) if row.trigger_flags_json else [],
            "laf_db": row.laf_db, "las_db": row.las_db,
            "impulse_db": row.impulse_db, "rise_db": row.rise_db,
            "background_delta_db": row.background_delta_db,
            "audio_path": row.audio_path, "audio_sha256": row.audio_sha256,
            "audio_bytes": row.audio_bytes,
            "retention_state": row.retention_state,
            "review_state": getattr(row, "review_state", "unreviewed"),
            "reviewed_by": getattr(row, "reviewed_by", None),
            "reviewed_at": (row.reviewed_at.isoformat()
                            if getattr(row, "reviewed_at", None) else None),
            "review_note": getattr(row, "review_note", None),
        }

    def review_event(self, event_id: str, state: str, reviewer: str | None,
                     note: str | None = None) -> dict | None:
        if state not in ("unreviewed", "confirmed", "false_positive"):
            raise ValueError("invalid review state")
        now = datetime.now(timezone.utc)
        with self.db.session_scope() as db:
            row = db.execute(
                select(EventRow).where(EventRow.event_id == event_id)
            ).scalars().first()
            if row is None:
                return None
            row.review_state = state
            row.reviewed_by = reviewer
            row.reviewed_at = now
            row.review_note = note
            db.add(EventReviewAuditRow(
                event_id=event_id, state=state, reviewer=reviewer,
                note=note, created_at=now))
            db.flush()
            return self._event_dict(row)

    def event_count(self, session_id: str, channel: str | None = None) -> int:
        with self.db.session_scope() as db:
            stmt = select(func.count(EventRow.id)).where(
                EventRow.session_id == session_id)
            if channel:
                stmt = stmt.where(EventRow.channel == channel)
            return int(db.execute(stmt).scalar_one())

    def has_verified_event_audio(self, session_id: str,
                                 channel: str | None = None) -> bool:
        with self.db.session_scope() as db:
            stmt = select(EventRow).where(
                EventRow.session_id == session_id,
                EventRow.audio_sha256.is_not(None),
                EventRow.audio_sha256 != "",
            )
            if channel:
                stmt = stmt.where(EventRow.channel == channel)
            return db.execute(stmt.limit(1)).scalars().first() is not None

    # ---------------- system anomalies / retention ----------------
    def insert_system_event(self, event) -> int:
        row = SystemEventRow(
            code=event.code, severity=event.severity, message=event.message,
            context_json=_json(event.context), start_utc=event.start_utc,
            created_at=event.start_utc,
        )
        with self.db.session_scope() as db:
            db.add(row)
            db.flush()
            return int(row.id)

    def list_system_events(self, limit: int = 100) -> list[dict]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(SystemEventRow).order_by(
                    SystemEventRow.start_utc.desc()).limit(limit)
            ).scalars().all()
            return [{
                "id": r.id, "code": r.code, "severity": r.severity,
                "message": r.message,
                "context": json.loads(r.context_json) if r.context_json else {},
                "start_utc": r.start_utc.isoformat(),
                "resolved": r.resolved,
            } for r in rows]

    def add_retention_audit(self, entry: AuditEntry) -> int:
        row = RetentionAuditRow(
            target_path=entry.target_path, action=entry.action,
            reason=entry.reason, mode=entry.mode, dry_run=entry.dry_run,
            bytes=entry.bytes, created_at=entry.created_at,
        )
        with self.db.session_scope() as db:
            db.add(row)
            db.flush()
            return int(row.id)

    def retention_audit(self, limit: int = 100) -> list[dict]:
        with self.db.session_scope() as db:
            rows = db.execute(
                select(RetentionAuditRow).order_by(
                    RetentionAuditRow.created_at.desc()).limit(limit)
            ).scalars().all()
            return [{
                "target_path": r.target_path, "action": r.action,
                "reason": r.reason, "mode": r.mode, "dry_run": r.dry_run,
                "bytes": r.bytes, "created_at": r.created_at.isoformat(),
            } for r in rows]

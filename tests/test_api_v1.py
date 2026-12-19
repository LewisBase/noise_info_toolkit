# -*- coding: utf-8 -*-
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.config import Settings
from app.domain.calibration import Calibration
from app.domain.dose import calculate_dose_increment
from app.domain.metrics import Metrics
from app.dsp.filters import design_bands, design_weighting
from app.dsp.processor import QCThresholds, StreamingNoiseProcessor


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        watch_dir=tmp_path / "audio", db_path=tmp_path / "db" / "noise.db",
        log_dir=tmp_path / "log", event_dir=tmp_path / "events",
        temp_dir=tmp_path / "temp", trash_dir=tmp_path / "trash",
        export_dir=tmp_path / "exports", retention_mode="debug",
    )


def _metrics():
    fs = 8000
    t = np.arange(fs) / fs
    x = 20e-6 * np.sqrt(2) * 10 ** (94 / 20) * np.sin(2 * np.pi * 1000 * t)
    p = StreamingNoiseProcessor(
        fs, design_weighting(fs), design_bands(fs), Calibration.pa(),
        QCThresholds())
    return p.process_block(x, datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0, "CH1")


def test_api_latest_history_and_health(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["retention_mode"] == "debug"

        created = client.post("/api/v1/sessions", json={"channel": "CH1"})
        assert created.status_code == 200
        sid = created.json()["session_id"]
        app.state.repo.insert_time_history(sid, _metrics())

        latest = client.get("/api/v1/metrics/latest", params={"channel": "CH1"})
        assert latest.status_code == 200
        assert latest.json()["laeq"] == _metrics().laeq
        assert latest.json()["recorded_at"] is not None
        future = client.get("/api/v1/metrics/latest", params={
            "channel": "CH1", "since": "2099-01-01T00:00:00+00:00"})
        assert future.status_code == 404

        hist = client.get("/api/v1/metrics/history", params={
            "channel": "CH1",
            "start": "2025-12-31T00:00:00+00:00",
            "end": "2026-01-02T00:00:00+00:00",
        })
        assert hist.status_code == 200
        assert hist.json()["count"] == 1
        assert hist.json()["total"] == 1
        minute = client.get("/api/v1/metrics/history", params={
            "channel": "CH1", "aggregate": "minute",
            "start": "2025-12-31T00:00:00+00:00",
            "end": "2026-01-02T00:00:00+00:00",
        })
        assert minute.status_code == 200
        assert minute.json()["aggregate"] == "minute"
        assert minute.json()["count"] == 1

        # A naive datetime must be rejected, not silently compared as text.
        bad = client.get("/api/v1/metrics/history", params={
            "channel": "CH1", "start": "2026-01-01T00:00:00"})
        assert bad.status_code == 422

        assert client.get("/api/v1/retention/status").json()["mode"] == "debug"
        assert client.post("/api/v1/retention/preview").json()["deleted"] == 0
        stopped = client.post("/api/v1/monitor/stop").json()
        assert stopped["status"] == "stopped"
        job = stopped["export_job"]
        assert job is not None
        deadline = time.monotonic() + 10
        while job.get("state") == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            job = client.get("/api/v1/export/status").json()["job"]
        assert job["state"] == "done"
        assert "metrics:CH1" in job["result"]
        assert Path(job["result"]["metrics:CH1"]).is_file()


def test_history_minute_aggregation_streams_beyond_10k_rows(
        tmp_path: Path, monkeypatch) -> None:
    app = create_app(_settings(tmp_path))
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [{
        "timestamp_utc": (start + timedelta(minutes=index)).isoformat(),
        "duration_s": 10.0,
        "laeq": 90.0,
    } for index in range(10001)]
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.repo, "iter_time_history",
                            lambda *args, **kwargs: iter(rows))
        response = client.get("/api/v1/metrics/history", params={
            "channel": "CH1", "aggregate": "minute",
            "start": start.isoformat(),
            "end": (start + timedelta(minutes=10001)).isoformat(),
            "limit": 50, "offset": 0,
        })
        payload = response.json()
        assert response.status_code == 200
        assert payload["total"] == 10001
        assert payload["count"] == 50
        assert payload["items"][0]["timestamp_utc"].startswith(
            "2026-01-01T00:00:00")


def test_history_minute_returns_kurtosis_adjusted_laeq_and_dose(
        tmp_path: Path) -> None:
    import math

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        repo = app.state.repo
        session_id = repo.create_session("CH1")
        metrics = Metrics(
            timestamp_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            duration_s=60.0, laeq=90.0, channel="CH1", calibrated=True,
            n_samples=100, s1=0.0, s2=100.0, s3=0.0, s4=1000.0)
        repo.insert_time_history(session_id, metrics)

        response = client.get("/api/v1/metrics/history", params={
            "channel": "CH1", "aggregate": "minute",
            "start": "2025-12-31T00:00:00+00:00",
            "end": "2026-01-02T00:00:00+00:00",
        })
        payload = response.json()
        item = payload["items"][0]
        expected_adjustment = 5.4 * math.log10(10.0 / 3.0)
        assert payload["kurtosis_lambda"] == 5.4
        assert item["beta_kurtosis"] == pytest.approx(10.0)
        assert item["laeq_adjusted"] == pytest.approx(
            90.0 + expected_adjustment)
        assert item["dose_niosh_adjusted"] == pytest.approx(
            calculate_dose_increment(90.0 + expected_adjustment, 60.0,
                                     "NIOSH"))
        assert item["cumulative_dose_niosh_adjusted"] == pytest.approx(
            item["dose_niosh_adjusted"])

        session = client.get(
            f"/api/v1/sessions/{session_id}/metrics",
            params={"channel": "CH1", "aggregate": "minute"})
        assert session.status_code == 200
        assert session.json()["items"][0]["laeq_adjusted"] == pytest.approx(
            90.0 + expected_adjustment)


def test_calibration_endpoint_requeues_quarantined(
        tmp_path: Path, monkeypatch) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        calls = []
        monkeypatch.setattr(
            app.state.service, "requeue_quarantined",
            lambda: calls.append(True) or 2)
        response = client.post("/api/v1/calibrations", json={
            "name": "cal-94", "unit": "Pa", "calibrated": True,
        })
        assert response.status_code == 200
        assert response.json()["requeued_files"] == 2
        assert calls

"""End-to-end regressions for reference levels, channel identity and exports."""
import csv
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient
from nptdms import ChannelObject, TdmsWriter

from app import __version__
from app.api.app import create_app
from app.config import Settings
from app.domain.calibration import Calibration
from app.domain.energy import summarize
from app.domain.metrics import Metrics
from app.dsp.aggregation import aggregate_segments
from app.services.processing_service import ProcessingService
from app.services.streaming_pipeline import PipelineConfig, process_tdms_file
from app.storage import Database, Repository
from app.web.formatters import energy_mean
from app.web.streamlit_app import _frame, _paired_levels

EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


def settings(root):
    return Settings(watch_dir=root / "audio", db_path=root / "db/test.db",
                    log_dir=root / "log", event_dir=root / "events",
                    temp_dir=root / "tmp", trash_dir=root / "trash",
                    export_dir=root / "export", retention_mode="debug",
                    require_calibration=True)


def recording(path, unit, seconds, silence=0, fs=8000):
    x = np.sqrt(2) * np.sin(2*np.pi*1000*np.arange(fs*seconds)/fs)
    x[:fs*silence] = 0
    if unit == "Pa":
        x *= 20e-6 * 10 ** (94/20)
    props = {"wf_increment": 1/fs, "wf_start_time": EPOCH.replace(tzinfo=None),
             "unit_string": unit}
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([ChannelObject("NoiseData", "Microphone", x, properties=props)])
    return path


@pytest.mark.parametrize("half", [5, 10])
def test_silence_survives_persistence(tmp_path, half):
    path = recording(tmp_path / "CH1_silence.tdms", "Pa", 2*half, half)
    result = process_tdms_file(path, PipelineConfig(event_dir=tmp_path / "events"))
    db = Database(tmp_path / "db")
    repo = Repository(db)
    channel = result.metrics[0].channel
    sid = repo.create_session(channel)
    for m in result.metrics:
        repo.insert_time_history(sid, m)
    rows = repo.list_time_history(channel)
    minute = repo.aggregate_minutes(rows)[0]
    assert minute["energy_seconds"]["lzeq"] == 2*half
    assert minute["energy_seconds"]["16kHz"] == 0
    assert minute["freq_spl"]["16kHz"] is None
    assert minute["lzeq"] == pytest.approx(94 + 10*math.log10(0.5))
    assert result.summary.lzeq == pytest.approx(minute["lzeq"])
    db.close()


def test_missing_is_not_silence_and_mixed_references_fail_closed():
    missing = Metrics(EPOCH, 10, channel="CH1")
    measured = Metrics(EPOCH, 10, laeq=94, channel="CH1")
    assert aggregate_segments([missing, measured]).laeq == pytest.approx(94)
    missing.energy_seconds = {"laeq": 10}
    assert aggregate_segments([missing, measured]).laeq == pytest.approx(90.9897)
    missing.calibrated = True
    with pytest.raises(ValueError):
        aggregate_segments([missing, measured])
    assert summarize([dict(laeq=94, calibrated=True),
                      dict(laeq=94, calibrated=False)])["mixed_units"]


def test_unequal_windows_and_paging(tmp_path):
    app = create_app(settings(tmp_path))
    with TestClient(app) as client:
        repo = app.state.repo
        sid = repo.create_session("CH1")
        rows = []
        for i, (level, seconds) in enumerate(((90, 10), (100, 1))):
            m = Metrics(EPOCH + timedelta(minutes=i), seconds, channel="CH1",
                        laeq=level, calibrated=True, level_unit="dB SPL")
            repo.insert_time_history(sid, m)
            rows.append(dict(timestamp_utc=EPOCH.isoformat(), laeq=level,
                             duration_s=seconds, freq_spl={"1kHz": level}))
        expected = 10*math.log10((10*1e9+1e10)/11)
        assert energy_mean([90, 100], [10, 1]) == pytest.approx(expected)
        assert repo.aggregate_minutes(rows)[0]["freq_spl"]["1kHz"] == pytest.approx(expected)
        for offset in [0, 1]:
            params = dict(channel="CH1", aggregate="minute", limit=1, offset=offset,
                          start=EPOCH.isoformat(), end=(EPOCH+timedelta(hours=1)).isoformat())
            for path in ("metrics/history", f"sessions/{sid}/metrics"):
                payload = client.get("/api/v1/"+path, params=params).json()
                assert payload["total"] == 2 and len(payload["items"]) == 1
                assert payload["summary"]["laeq"] == pytest.approx(expected)


def test_calibration_is_scoped_and_traceable(tmp_path):
    cfg = settings(tmp_path)
    db = Database(cfg.db_path)
    service = ProcessingService(cfg, db)
    repo = service.repo
    def add(gain, ch=None):
        return repo.add_calibration(Calibration("A", "counts", gain, calibrated=True),
                                    "A", channel=ch, microphone="M1")
    global_id = add(0.5)
    first = add(1, "CH1")
    for ch in ["CH1", "CH2"]:
        service.process_path(recording(tmp_path / f"{ch}_raw.tdms", "counts", 2))
    one = repo.list_file_results("CH1")[0]
    two = repo.list_file_results("CH2")[0]
    assert one["calibration"]["id"] == first
    assert one["calibration"]["source"] == "channel"
    assert one["calibration"]["microphone"] == "M1"
    assert two["calibration"]["id"] == global_id
    assert one["laeq"] - two["laeq"] == pytest.approx(20*math.log10(2))
    assert one["processor_version"] == __version__
    second = add(2, "CH1")
    assert repo.current_calibration("CH1")["id"] == second != first
    assert repo.get_file_result(one["id"])["calibration"]["pa_per_unit"] == 1
    service.process_path(recording(tmp_path / "CH1_new.tdms", "counts", 3))
    assert repo.current_session("CH1")["id"] != one["session_id"]
    service.process_path(recording(tmp_path / "CH1_pa.tdms", "Pa", 2))
    by_name = {r["file_name"]: r for r in repo.list_file_results("CH1")}
    assert by_name["CH1_pa.tdms"]["calibration"]["source"] == "tdms"
    assert by_name["CH1_pa.tdms"]["calibration"]["id"] is None
    service.process_path(recording(tmp_path / "CH2_volts.tdms", "V", 2))
    assert len(repo.list_file_results("CH2")) == 1
    assert len(repo.job_file_paths(("quarantined",), channel="CH2", calibration_only=True)) == 1
    assert not repo.job_file_paths(("quarantined",), channel="CH1", calibration_only=True)
    service.stop()
    db.close()


def test_legacy_database_reopens_twice(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE calibrations(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
            unit TEXT, pa_per_unit REAL, offset_pa REAL, offset_db REAL,
            calibrated INTEGER, certificate TEXT, created_at TEXT);
        INSERT INTO calibrations VALUES
            (1,'old','counts',0.1,0,0,1,NULL,'2026-01-01T00:00:00+00:00');
    """)
    conn.close()
    for _ in range(2):
        db = Database(path)
        repo = Repository(db)
        assert repo.current_calibration("CH2")["name"] == "old"
        assert repo.add_calibration(Calibration.pa(), "old", channel="CH1") > 1
        db.close()


def test_channel_discovery_and_calibration_api(tmp_path):
    cfg = settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        for ch in ["CH1", "CH2"]:
            recording(cfg.watch_dir / f"{ch}_sample.tdms", "counts", 1)
        assert client.get("/api/v1/channels").json()["items"] == ["CH1", "CH2"]
        uri = "/api/v1/calibrations"
        body = dict(channel="CH1", name="cal", unit="counts", microphone="SN-01")
        assert client.post(uri, json=dict(body, pa_per_unit=0)).status_code == 422
        assert client.post(uri, json=body).status_code == 200
        assert client.get(uri+"?channel=CH1").json()["items"][0]["microphone"] == "SN-01"
        assert client.get(uri+"/current?channel=CH2").status_code == 404


def test_csv_parts_collisions_and_counts(tmp_path):
    db = Database(tmp_path / "db")
    repo = Repository(db)
    for ch in ["CH1:Mic", "CH1_Mic"]:
        sid = repo.create_session(ch)
        for i in range(3):
            repo.insert_time_history(sid, Metrics(EPOCH, 1, channel=ch, laeq=90+i))
    files = repo.export_results_csv(tmp_path / "out", limit=2)
    manifest = json.loads(Path(files["manifest"]).read_text(encoding="utf-8"))
    assert manifest["actual"] == manifest["expected"]
    assert manifest["actual"]["metrics"] == 6
    assert len(manifest["files"]) == 4
    for entry in manifest["files"]:
        with (tmp_path / "out" / entry["file"]).open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == entry["rows"] <= 2
        assert all(row["channel"] == entry["channel"] for row in rows)
    db.close()


def test_matching_keeps_gaps_and_rejects_mixed_units():
    base = [dict(timestamp_utc=(EPOCH+timedelta(minutes=i)).isoformat(), duration_s=10,
                 laeq=90, valid=True, calibrated=True, level_unit="dB SPL",
                 freq_spl={"1kHz": 90}, coverage=[[0, 0, 10]]) for i in range(4)]
    other = [dict(base[0], laeq=94, freq_spl={"1kHz": 93}),
             dict(base[2], level_unit="dBFS"), dict(base[3], coverage=[[5, 0, 10]])]
    data = _paired_levels(_frame(base), _frame(other))
    assert data.delta_db.dropna().tolist() == [4]
    assert data.delta_1kHz.dropna().tolist() == [3]


def test_sse_filters_live_messages(tmp_path, monkeypatch):
    app = create_app(settings(tmp_path))
    async def events():
        for name in ["CH1", "CH2", "CH3"]:
            yield {"type": "metric", "item": {"channel": name}}
        yield {"type": "event", "item": {"channel": "CH2"}}
        yield {"type": "system_event", "item": {"code": "ok"}}
    monkeypatch.setattr(app.state.bus, "subscribe", events)
    with TestClient(app) as client:
        uri = "/api/v1/stream?channel=CH1"
        response = client.get(uri).text
        assert "CH1" in response and "CH2" not in response and "system_event" in response
        response = client.get(uri+"&compare=CH2").text
        assert "CH2" in response and "CH3" not in response and "event: event" not in response


def test_tdms_duplicate_names_across_groups_are_distinct(tmp_path):
    cfg = settings(tmp_path)
    db = Database(cfg.db_path)
    service = ProcessingService(cfg, db)
    path = tmp_path / "CH1_multi.tdms"
    props = {"wf_increment": 1/8000, "unit_string": "Pa"}
    x = np.sin(2*np.pi*1000*np.arange(8000)/8000)
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([ChannelObject("A", "Mic", x, properties=props),
                              ChannelObject("B", "Mic", 2*x, properties=props)])
    service.process_path(path)
    files = sorted(service.repo.list_file_results(), key=lambda r: r["channel"])
    assert len(files) == 2
    assert files[1]["laeq"] - files[0]["laeq"] == pytest.approx(20*math.log10(2))
    with pytest.raises(ValueError, match="missing or ambiguous"):
        service.process_path(path, "CH1:Missing")
    service.stop()
    db.close()


def test_history_summary_and_comparison_across_pages():
    from streamlit.testing.v1 import AppTest

    ui = AppTest.from_string("""
import streamlit as st
from datetime import timedelta
from app.web.streamlit_app import render_history

class Client:
    def history_page(self, channel, start, end, limit, offset, aggregate, recorded_since):
        calls.append((channel, recorded_since))
        items = []
        for i in range(offset, min(offset + limit, 600)):
            level = 80 if i < 500 else 100
            items.append(dict(timestamp_utc=(start+timedelta(minutes=i)).isoformat(),
                              duration_s=60, calibrated=True, level_unit="dB SPL",
                              laeq=level, laf=level, las=level, lceq=level,
                              lzpeak=level, lcpeak=level, lapeak=level))
        return dict(total=600, items=items,
                    summary=dict(measured_s=36000, duration_s=36000,
                                 laeq=92.43038, dose_niosh=6))
calls = []
render_history(Client(), 'CH1', ['CH2'])
st.session_state['calls'] = calls
""", default_timeout=25)
    ui.run()
    for page in (1, 2):
        if page == 2:
            next(i for i in ui.number_input if i.label == "页码").set_value(2)
            ui.run()
        assert not ui.exception
        assert ui.session_state["calls"] == [("CH1", None), ("CH2", None)]
        stats = {m.label: m.value for m in ui.metric}
        assert stats["平均 LAeq"] == "92.4 dB SPL"
        assert stats["NIOSH 累计"] == "6.000 %"
        assert len(ui.get("download_button")) == 2

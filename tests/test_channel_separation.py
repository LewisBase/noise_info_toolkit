# -*- coding: utf-8 -*-
"""Two recorder files (CH1_/CH2_ names, same internal channel) stay separate."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

nptdms = pytest.importorskip("nptdms")
from nptdms import ChannelObject, TdmsWriter  # noqa: E402

from app.config import Settings  # noqa: E402
from app.io.tdms_source import filename_channel  # noqa: E402
from app.services.processing_service import ProcessingService  # noqa: E402


def write_tdms(path: Path, level_db: float = 94.0, seconds: int = 3,
               fs: int = 8000, internal: str = "Microphone") -> Path:
    t = np.arange(fs * seconds) / fs
    rms = 20e-6 * 10 ** (level_db / 20)
    signal = (rms * np.sqrt(2) * np.sin(2 * np.pi * 1000 * t)).astype(np.float64)
    channel = ChannelObject(
        "NoiseData", internal, signal,
        properties={
            "wf_increment": 1.0 / fs,
            "wf_start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "unit_string": "Pa",
        })
    with TdmsWriter(str(path)) as writer:
        writer.write_segment([channel])
    return path


def test_filename_channel_prefixes() -> None:
    assert filename_channel("CH1_20261205_152250.tdms") == "CH1"
    assert filename_channel("ch2-recording-01.TDMS") == "CH2"
    assert filename_channel("MIC3_0001.tdms") == "MIC3"
    assert filename_channel("noise_20261205.tdms") is None


def test_two_channels_are_processed_and_exported_separately(tmp_path: Path) -> None:
    settings = Settings(
        watch_dir=tmp_path / "audio",
        db_path=tmp_path / "db" / "noise.db",
        log_dir=tmp_path / "log",
        event_dir=tmp_path / "events",
        temp_dir=tmp_path / "temp",
        trash_dir=tmp_path / "trash",
        export_dir=tmp_path / "exports",
        read_window_s=1.0,
        analysis_step_s=1.0,
        persist_window_s=1.0,
        event_pre_s=0.5,
        event_post_s=0.5,
        event_max_s=2.0,
        retention_mode="debug",
    )
    settings.watch_dir.mkdir(parents=True, exist_ok=True)
    ch1 = write_tdms(settings.watch_dir / "CH1_20261205_152250.tdms", 94.0)
    ch2 = write_tdms(settings.watch_dir / "CH2_20261205_152251.tdms", 96.0)

    service = ProcessingService(settings)
    try:
        service.process_path(ch1)
        service.process_path(ch2)
    finally:
        service.stop()

    repo = service.repo
    assert repo.list_channels() == ["CH1", "CH2"]

    # Each recording keeps its own session and file-result row.
    assert repo.current_session("CH1")["channel"] == "CH1"
    assert repo.current_session("CH2")["channel"] == "CH2"
    results = repo.list_file_results()
    assert len(results) == 2
    by_channel = {row["channel"]: row for row in results}
    assert by_channel["CH1"]["file_name"] == "CH1_20261205_152250.tdms"
    assert by_channel["CH2"]["file_name"] == "CH2_20261205_152251.tdms"
    assert by_channel["CH1"]["id"] != by_channel["CH2"]["id"]

    # Event audio is captured in a per-channel directory.
    for channel in ("CH1", "CH2"):
        clips = list((settings.event_dir / channel).glob("*.wav"))
        assert clips, f"no event audio for {channel}"

    # Export never mixes channels into one file.
    paths = repo.export_results_csv(settings.export_dir)
    assert "metrics:CH1" in paths and "metrics:CH2" in paths
    assert "file_results:CH1" in paths and "file_results:CH2" in paths

    ch1_metrics = Path(paths["metrics:CH1"]).read_text(encoding="utf-8-sig")
    ch2_metrics = Path(paths["metrics:CH2"]).read_text(encoding="utf-8-sig")
    assert "CH1" in ch1_metrics and "CH2" not in ch1_metrics
    assert "CH2" in ch2_metrics and "CH1" not in ch2_metrics

    ch1_files = Path(paths["file_results:CH1"]).read_text(encoding="utf-8-sig")
    assert "CH1_20261205_152250.tdms" in ch1_files
    assert "CH2_20261205_152251.tdms" not in ch1_files

# -*- coding: utf-8 -*-
"""Core SciPy DSP regression tests (vertical slice)."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pytest

from app.domain.calibration import Calibration
from app.dsp.aggregation import aggregate_segments
from app.dsp.event_detector import EventConfig, EventDetector
from app.dsp.filters import design_bands, design_weighting
from app.dsp.processor import QCThresholds, StreamingNoiseProcessor


FS = 48000
REF = 20e-6


def tone(freq: float, spl: float, duration: float,
         fs: int = FS, phase: float = 0.0) -> np.ndarray:
    n = int(round(fs * duration))
    t = np.arange(n) / fs
    rms = REF * (10.0 ** (spl / 20.0))
    return (rms * np.sqrt(2.0) * np.sin(2.0 * np.pi * freq * t + phase)).astype(np.float64)


def make_processor(fs: int = FS) -> StreamingNoiseProcessor:
    return StreamingNoiseProcessor(
        fs=fs,
        weighting=design_weighting(fs),
        bands=design_bands(fs, order=4),
        calibration=Calibration.pa(),
        qc=QCThresholds(),
    )


def test_pure_tone_1k_94db() -> None:
    processor = make_processor()
    metrics = processor.process_block(
        tone(1000, 94, 1.0), datetime.now(timezone.utc), 1.0, "CH1")
    assert metrics.laeq == pytest.approx(94.0, abs=0.5)
    assert metrics.lceq == pytest.approx(94.0, abs=0.5)
    assert metrics.lzeq == pytest.approx(94.0, abs=0.5)
    assert metrics.freq_spl[4] == pytest.approx(94.0, abs=1.0)
    assert metrics.calibrated is True
    assert metrics.level_unit == "dB SPL"


def test_a_weighting_100hz() -> None:
    processor = make_processor()
    metrics = processor.process_block(
        tone(100, 94, 1.0), datetime.now(timezone.utc), 1.0)
    # IEC A-weighting at 100 Hz is -19.1 dB.
    assert metrics.laeq == pytest.approx(74.9, abs=1.5)


def test_silence_is_none_not_nan() -> None:
    processor = make_processor()
    metrics = processor.process_block(
        np.zeros(FS, dtype=np.float64), datetime.now(timezone.utc), 1.0)
    assert metrics.laeq is None
    assert metrics.lzeq is None
    assert metrics.freq_spl[4] is None
    assert metrics.valid is True
    assert metrics.artifact is False


def test_blocks_are_stateful() -> None:
    """20 Hz energy must be independent of block size when state is kept."""
    signal = tone(20, 94, 20.0)
    results = []
    for block_s in (1.0, 5.0, 10.0):
        processor = make_processor()
        step = int(round(FS * block_s))
        values = []
        for offset in range(0, signal.size - step + 1, step):
            m = processor.process_block(
                signal[offset:offset + step],
                datetime.now(timezone.utc), block_s)
            if m.laeq is not None:
                values.append(m.laeq)
        # Skip filter warm-up, then energy average.
        values = values[1:]
        energy = 10.0 * np.log10(np.mean(10.0 ** (np.array(values) / 10.0)))
        results.append(energy)
    assert max(results) - min(results) <= 0.5


def test_aggregate_10s_and_dose() -> None:
    processor = make_processor()
    segments = []
    for i in range(10):
        segments.append(processor.process_block(
            tone(1000, 94, 1.0), datetime.now(timezone.utc), 1.0, "CH1"))
    row = aggregate_segments(segments, "CH1")
    assert row.duration_s == pytest.approx(10.0)
    assert row.laeq == pytest.approx(94.0, abs=0.5)
    assert row.dose_frac_niosh > 0
    assert row.n_samples == 10 * FS


def test_event_detector_overload() -> None:
    detector = EventDetector(EventConfig())
    m = make_processor().process_block(
        tone(1000, 94, 1.0), datetime.now(timezone.utc), 1.0)
    m.lzpeak = 141.0
    result = detector.check(m)
    assert result.event_type == 3
    assert result.is_overload is True
    assert m.event_type == 3


def test_48k_band_design_marks_nyquist_limits() -> None:
    bands = design_bands(16000, order=4)
    assert bands.sos[-1] is None      # 16 kHz band above Nyquist
    assert bands.sos[0] is not None


def _max_error_16k(design, kind: str) -> float:
    from app.dsp.filters import (IEC_A_REFERENCE_DB, IEC_C_REFERENCE_DB,
                                 response_db)
    ref = IEC_A_REFERENCE_DB if kind == "A" else IEC_C_REFERENCE_DB
    freqs = [f for f in ref if f < min(design.fs / 2, 16000.0)]
    sos = design.a_sos if kind == "A" else design.c_sos
    gain = design.a_gain if kind == "A" else design.c_gain
    actual = response_db(sos, gain, freqs, design.fs)
    return float(max(abs(a - ref[f]) for a, f in zip(actual, freqs)))


def test_fitted_weighting_class_limits() -> None:
    from app.dsp.filters import design_weighting
    for fs in (8000, 16000, 32000, 44100, 48000):
        design = design_weighting(fs)
        assert design.version.startswith("scipy-fit")
        # Class 1 (±0.7 dB) in the measurement band up to 16 kHz.
        assert _max_error_16k(design, "A") <= 0.7
        assert _max_error_16k(design, "C") <= 0.7


def test_weighting_cache_has_no_spurious_resonance() -> None:
    """Regression: a sparse fit once produced +40 dB at ~fs/4."""
    from app.dsp.filters import design_weighting, response_db
    import numpy as _np
    for fs in (8000, 16000, 32000, 44100, 48000):
        design = design_weighting(fs)
        dense = _np.geomspace(20.0, fs / 2 * 0.98, 240)
        a_db = response_db(design.a_sos, design.a_gain, dense, fs)
        c_db = response_db(design.c_sos, design.c_gain, dense, fs)
        assert a_db.max() <= 2.0, f"{fs} Hz A peaks at {a_db.max():.1f} dB"
        assert c_db.max() <= 2.0, f"{fs} Hz C peaks at {c_db.max():.1f} dB"


def test_invalid_cache_is_rejected() -> None:
    import numpy as _np
    from scipy.signal import zpk2sos
    from app.dsp.filters import WeightingDesign, _cache_is_valid
    fs = 48000
    # A pole pair close to the unit circle at fs/4 rings +40 dB there.
    angle = _np.pi / 2
    radius = 0.9999
    poles = [radius * _np.exp(1j * angle), radius * _np.exp(-1j * angle)]
    sos = zpk2sos([0j] * 4, poles, 1.0, pairing="nearest")
    bad = WeightingDesign(fs=fs, a_sos=sos, a_gain=1.0, c_sos=sos, c_gain=1.0)
    assert _cache_is_valid(bad) is False


def test_low_frequency_long_block_is_stable() -> None:
    """A-weighting must not ring/grow on low-frequency input."""
    from datetime import datetime, timezone
    from app.domain.calibration import Calibration
    from app.dsp.filters import design_bands, design_weighting
    from app.dsp.processor import QCThresholds

    fs = 48000
    t = np.arange(fs * 10) / fs
    x = 1.0 * np.sqrt(2) * np.sin(2 * np.pi * 50 * t)
    p = StreamingNoiseProcessor(
        fs, design_weighting(fs), design_bands(fs), Calibration.pa(),
        QCThresholds())
    levels = []
    for i in range(10):
        m = p.process_block(x[i * fs:(i + 1) * fs],
                            datetime(2026, 1, 1, tzinfo=timezone.utc),
                            1.0, "CH1")
        levels.append(m)
    assert all(m.laeq is not None and m.lzeq is not None for m in levels)
    # A-weighting at 50 Hz is about -30 dB; it must be well below Z.
    assert np.mean([m.laeq for m in levels]) < np.mean([m.lzeq for m in levels]) - 10
    # Last second must not be much louder than the first (no growing filter).
    assert levels[-1].laeq < levels[0].laeq + 3.0


def test_uncalibrated_levels_are_dbfs_not_spl() -> None:
    from datetime import datetime, timezone
    from app.domain.calibration import Calibration
    from app.dsp.filters import design_bands, design_weighting

    fs = 8000
    x = np.full(fs, 0.1)
    p = StreamingNoiseProcessor(
        fs, design_weighting(fs), design_bands(fs),
        Calibration.uncalibrated("counts"))
    m = p.process_block(x, datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert m.calibrated is False
    assert m.level_unit == "dBFS"
    # 0.1 RMS -> -20 dBFS, not 0.1 Pa -> ~74 dB SPL.
    assert m.lzeq == pytest.approx(20 * np.log10(0.1), abs=0.2)

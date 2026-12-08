# -*- coding: utf-8 -*-
"""Known-answer tests: compare the DSP chain with closed-form / IEC values.

Every expectation here is derived from theory, not from a previous run:
- IEC 61672-1 A/C weighting reference values;
- Leq of a sine with known RMS;
- peak of a sine = RMS + 3.01 dB;
- kurtosis of a sine = 1.5;
- 1/3-octave band level of a tone at the band centre;
- NIOSH/OSHA/EU dose definitions;
- energy (not arithmetic) averaging.
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pytest

from app.domain.calibration import Calibration
from app.domain.dose import (DoseStandard, calculate_dose_increment,
                             calculate_lex, calculate_twa)
from app.dsp.aggregation import aggregate_segments
from app.dsp.filters import (IEC_A_REFERENCE_DB, IEC_C_REFERENCE_DB,
                             design_bands, design_weighting,
                             max_weighting_error)
from app.dsp.processor import QCThresholds, StreamingNoiseProcessor

FS = 48000
REF = 20e-6


def tone(freq: float, spl: float, seconds: float, fs: int = FS) -> np.ndarray:
    n = int(round(fs * seconds))
    t = np.arange(n) / fs
    rms = REF * 10.0 ** (spl / 20.0)
    return rms * np.sqrt(2.0) * np.sin(2.0 * np.pi * freq * t)


def processor(fs: int = FS, cal: Calibration | None = None
              ) -> StreamingNoiseProcessor:
    return StreamingNoiseProcessor(fs, design_weighting(fs),
                                   design_bands(fs, 4),
                                   cal or Calibration.pa(), QCThresholds())


def steady(freq: float, spl: float = 94.0, cal: Calibration | None = None):
    """Third 1 s block of a 3 s tone (filters warmed up)."""
    p = processor(cal=cal)
    x = tone(freq, spl, 1.0)
    result = None
    for _ in range(3):
        result = p.process_block(
            x, datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
    return result


# --------------------------------------------------------------- weighting --
def test_weighting_matches_iec_tables() -> None:
    design = design_weighting(FS)
    assert design.version.startswith("scipy-fit")
    assert max_weighting_error(design, kind="A") <= 0.7
    assert max_weighting_error(design, kind="C") <= 0.7


@pytest.mark.parametrize("freq", [125.0, 250.0, 1000.0, 2000.0, 4000.0])
def test_tone_levels_follow_a_and_c_weighting(freq: float) -> None:
    m = steady(freq)
    assert m.lzeq == pytest.approx(94.0, abs=0.1)
    assert m.laeq == pytest.approx(94.0 + IEC_A_REFERENCE_DB[freq], abs=0.8)
    assert m.lceq == pytest.approx(94.0 + IEC_C_REFERENCE_DB[freq], abs=0.5)


def test_96k_falls_back_to_class2_weighting() -> None:
    """Only 8k-48k have fitted coefficient caches; 96k uses matched-z."""
    design = design_weighting(96000)
    assert design.version == "matched-z"
    assert max_weighting_error(design, kind="A") <= 1.5
    assert max_weighting_error(design, kind="C") <= 1.5


# -------------------------------------------------------- levels and peaks --
def test_peak_and_kurtosis_of_sine() -> None:
    m = steady(1000.0)
    # A sine of 94 dB RMS has peaks at +3.01 dB; a sine has beta2 = 1.5.
    assert m.lzpeak == pytest.approx(94.0 + 3.0103, abs=0.05)
    assert m.lapeak == pytest.approx(97.0, abs=0.1)
    assert m.kurtosis_total == pytest.approx(1.5, abs=0.02)
    assert m.kurtosis_a == pytest.approx(1.5, abs=0.02)


def test_sample_peak_limitation_near_nyquist() -> None:
    """Documented limitation: sample peak can miss the true crest factor.

    An 8 kHz tone at 48 kHz has 6 samples per cycle, so the sample maximum is
    cos(30 deg) = 0.866 of the true peak (-1.25 dB).  A true-peak
    (oversampled) meter would read 97.01 dB.
    """
    m = steady(8000.0)
    assert 95.5 <= m.lzpeak <= 96.2


# ------------------------------------------------------------ time weighting --
def test_fast_and_slow_time_weighting() -> None:
    m = processor().process_block(
        tone(1000.0, 94.0, 1.0), datetime(2026, 1, 1, tzinfo=timezone.utc),
        1.0)
    # Fast (125 ms) after 1 s is settled; slow (1 s) is 1-1/e of the step.
    assert m.laf == pytest.approx(94.0, abs=0.15)
    assert m.las == pytest.approx(94.0 - 1.99, abs=0.2)

    p = processor()
    last = None
    for _ in range(5):
        last = p.process_block(
            tone(1000.0, 94.0, 1.0),
            datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
    assert last.las == pytest.approx(94.0, abs=0.1)


# ------------------------------------------------------------ 1/3 octave ----
def test_band_levels_for_a_tone() -> None:
    m = steady(1000.0)
    assert m.freq_spl[4] == pytest.approx(94.0, abs=0.3)   # 1 kHz band
    assert m.freq_spl[3] < 60.0                            # 500 Hz band
    assert m.freq_spl[5] < 60.0                            # 2 kHz band

    m125 = steady(125.0)
    assert m125.freq_spl[1] == pytest.approx(94.0, abs=0.3)


def _analytic_a_power_db(freqs: np.ndarray) -> np.ndarray:
    """IEC A-weighting as a *power* gain in dB (independent of the filter)."""
    f = np.asarray(freqs, dtype=float)
    ratio = (12194.217 ** 2 * f ** 4) / (
        (f ** 2 + 20.598997 ** 2)
        * np.sqrt((f ** 2 + 107.65265 ** 2) * (f ** 2 + 737.86223 ** 2))
        * (f ** 2 + 12194.217 ** 2))
    return 20.0 * np.log10(ratio + 1e-30) + 2.0


def _noise_la_gain(kind: str) -> float:
    f = np.linspace(1.0, FS / 2, 60001)
    power = 10 ** (_analytic_a_power_db(f) / 10.0)
    if kind == "white":
        return float(10 * np.log10(np.mean(power[1:])))
    return float(10 * np.log10(np.sum(power[1:] / f[1:]) / np.sum(1 / f[1:])))


def test_pink_noise_bands_are_flat() -> None:
    rng = np.random.default_rng(7)
    n = FS * 10
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, 1 / FS)
    spec[1:] /= np.sqrt(freqs[1:])
    pink = np.fft.irfft(spec, n)
    pink = pink / np.sqrt(np.mean(pink ** 2)) * REF * 10 ** (94 / 20)

    p = processor()
    levels = [p.process_block(pink[i * FS:(i + 1) * FS],
                              datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
              for i in range(10)]
    agg = aggregate_segments(levels, "CH1")
    bands = np.array([v for v in agg.freq_spl if v is not None])
    assert bands.size == 9
    assert bands.max() - bands.min() <= 1.0
    # A-weighted level must follow the analytic A curve, not exceed the Z level.
    assert agg.laeq == pytest.approx(agg.lzeq + _noise_la_gain("pink"), abs=0.8)
    assert agg.laeq < agg.lzeq


def test_white_noise_a_weighting_matches_analytic() -> None:
    rng = np.random.default_rng(11)
    n = FS * 10
    x = rng.standard_normal(n)
    x = x / np.sqrt(np.mean(x ** 2)) * REF * 10 ** (94 / 20)
    p = processor()
    levels = [p.process_block(x[i * FS:(i + 1) * FS],
                              datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
              for i in range(10)]
    agg = aggregate_segments(levels, "CH1")
    assert agg.lzeq == pytest.approx(94.0, abs=0.2)
    assert agg.laeq == pytest.approx(agg.lzeq + _noise_la_gain("white"),
                                     abs=0.5)
    # ~ -2.7 dB: A-weighting removes most of the low-frequency half.
    assert _noise_la_gain("white") < 0.0


# ---------------------------------------------------------- aggregation -----
def test_aggregation_is_energy_weighted() -> None:
    p = processor()
    quiet = p.process_block(tone(1000.0, 90.0, 1.0),
                            datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
    loud = p.process_block(tone(1000.0, 100.0, 9.0),
                           datetime(2026, 1, 1, tzinfo=timezone.utc), 9.0)
    row = aggregate_segments([quiet, loud])
    expected = 10 * np.log10((10 ** 9.0 * 1 + 10 ** 10.0 * 9) / 10.0)
    assert row.laeq == pytest.approx(expected, abs=0.05)
    assert row.laeq != pytest.approx((90 + 100) / 2)  # not arithmetic


# --------------------------------------------------------------- dose -------
@pytest.mark.parametrize("standard, laeq, hours, expected", [
    (DoseStandard.NIOSH, 85.0, 8.0, 100.0),
    (DoseStandard.NIOSH, 88.0, 4.0, 100.0),
    (DoseStandard.NIOSH, 94.0, 1.0, 100.0),
    (DoseStandard.NIOSH, 85.0, 4.0, 50.0),
    (DoseStandard.OSHA_PEL, 90.0, 8.0, 100.0),
    (DoseStandard.OSHA_HCA, 85.0, 8.0, 100.0),
    (DoseStandard.EU_ISO, 85.0, 8.0, 100.0),
])
def test_dose_known_answers(standard, laeq, hours, expected) -> None:
    got = calculate_dose_increment(laeq, hours * 3600.0, standard)
    assert got == pytest.approx(expected, abs=0.05)


def test_twa_and_lex_known_answers() -> None:
    assert calculate_twa(100.0, DoseStandard.NIOSH) == pytest.approx(85.0)
    assert calculate_lex(100.0, DoseStandard.NIOSH) == pytest.approx(85.0)
    assert calculate_twa(50.0, DoseStandard.NIOSH) == pytest.approx(81.99, abs=0.02)
    assert calculate_lex(50.0, DoseStandard.NIOSH) == pytest.approx(81.99, abs=0.02)
    assert calculate_twa(50.0, DoseStandard.OSHA_PEL) == pytest.approx(85.0, abs=0.02)


# ---------------------------------------------------------- calibration -----
def test_volts_with_sensitivity_and_preamp_roundtrip() -> None:
    sensitivity_mv_pa, preamp_db = 50.0, 20.0
    pa = tone(1000.0, 94.0, 3.0)
    preamp = 10 ** (preamp_db / 20)
    volts = pa * sensitivity_mv_pa / 1000.0 * preamp
    cal = Calibration.from_tdms_properties({
        "unit_string": "V",
        "Sensor_Sensitivity": sensitivity_mv_pa,
        "preamp_gain_db": preamp_db,
    })
    assert cal.pa_per_unit == pytest.approx(2.0)
    m = processor(cal=cal).process_block(
        volts * cal.pa_per_unit, datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
    assert m.laeq == pytest.approx(94.0, abs=0.1)
    assert m.level_unit == "dB SPL"


def test_counts_without_calibration_read_dbfs() -> None:
    m = processor(cal=Calibration.uncalibrated("counts")).process_block(
        np.full(FS, 0.1), datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0)
    assert m.calibrated is False
    assert m.level_unit == "dBFS"
    assert m.lzeq == pytest.approx(20 * np.log10(0.1), abs=0.1)

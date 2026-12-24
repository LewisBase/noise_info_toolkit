# -*- coding: utf-8 -*-
"""Duration-weighted aggregation of streaming metric windows."""
from __future__ import annotations

from typing import Iterable, Optional, Sequence

import numpy as np

from app.domain.energy import Energy
from app.domain.metrics import BAND_COUNT, BAND_NAMES, FreqBandMoments, Metrics
from app.dsp.processor import kurtosis_from_moments


def energy_average(values: Iterable[Optional[float]],
                   weights: Iterable[float]) -> Optional[float]:
    acc = Energy()
    for value, weight in zip(values, weights):
        acc.add(value, weight)
    return acc.level


def _max_optional(values: Iterable[Optional[float]]) -> Optional[float]:
    valid = [float(v) for v in values if v is not None and np.isfinite(v)]
    return max(valid) if valid else None


def aggregate_segments(segments: Sequence[Metrics],
                       channel: str | None = None) -> Metrics:
    if not segments:
        raise ValueError("cannot aggregate empty segments")
    total_duration = sum(float(s.duration_s) for s in segments)
    if total_duration <= 0:
        raise ValueError("total duration must be positive")
    if len({(s.channel, s.calibrated, s.level_unit, s.calibration_id)
            for s in segments}) != 1:
        raise ValueError("cannot combine channels, references or calibration versions")
    last = segments[-1]

    out = Metrics(
        timestamp_utc=segments[0].timestamp_utc,
        duration_s=total_duration,
        channel=channel if channel is not None else last.channel,
    )
    out.calibration_id = last.calibration_id

    def average(name: str, index: int | None = None) -> float | None:
        acc = Energy()
        for segment in segments:
            value = getattr(segment, name) if index is None else segment.freq_spl[index]
            seconds = segment.energy_seconds.get(name, None if segment.valid else 0.0)
            acc.add(value, segment.duration_s, measured=seconds)
        out.energy_seconds[name] = acc.seconds
        return acc.level

    out.laeq = average("laeq")
    out.lceq = average("lceq")
    out.lzeq = average("lzeq")

    out.lafmax = _max_optional(s.lafmax for s in segments)
    out.lasmax = _max_optional(s.lasmax for s in segments)
    out.lcsmax = _max_optional(s.lcsmax for s in segments)
    out.lzpeak = _max_optional(s.lzpeak for s in segments)
    out.lcpeak = _max_optional(s.lcpeak for s in segments)
    out.lapeak = _max_optional(s.lapeak for s in segments)

    # Instantaneous time-weighted values are represented by the last window.
    out.laf = last.laf
    out.las = last.las
    out.lcf = last.lcf
    out.lcs = last.lcs

    out.freq_spl = tuple(average(name, i) for i, name in enumerate(BAND_NAMES))
    out.freq_moments = tuple(
        FreqBandMoments(
            n=sum(s.freq_moments[i].n for s in segments),
            s1=sum(s.freq_moments[i].s1 for s in segments),
            s2=sum(s.freq_moments[i].s2 for s in segments),
            s3=sum(s.freq_moments[i].s3 for s in segments),
            s4=sum(s.freq_moments[i].s4 for s in segments),
        )
        for i in range(BAND_COUNT)
    )

    out.dose_frac_niosh = sum(s.dose_frac_niosh for s in segments)
    out.dose_frac_osha_pel = sum(s.dose_frac_osha_pel for s in segments)
    out.dose_frac_osha_hca = sum(s.dose_frac_osha_hca for s in segments)
    out.dose_frac_eu_iso = sum(s.dose_frac_eu_iso for s in segments)

    out.n_samples = sum(s.n_samples for s in segments)
    out.s1 = sum(s.s1 for s in segments)
    out.s2 = sum(s.s2 for s in segments)
    out.s3 = sum(s.s3 for s in segments)
    out.s4 = sum(s.s4 for s in segments)
    out.beta_kurtosis = kurtosis_from_moments(
        out.n_samples, out.s1, out.s2, out.s3, out.s4)
    out.kurtosis_total = out.beta_kurtosis
    out.kurtosis_a = _max_optional(s.kurtosis_a for s in segments)
    out.kurtosis_c = _max_optional(s.kurtosis_c for s in segments)

    out.overload = any(s.overload for s in segments)
    out.underrange = any(s.underrange for s in segments)
    out.wearing = all(s.wearing for s in segments)
    out.valid = all(s.valid for s in segments)
    out.artifact = any(s.artifact for s in segments)
    out.event_type = max(s.event_type for s in segments)
    out.event_severity = max(s.event_severity for s in segments)
    out.calibrated = all(s.calibrated for s in segments)
    out.level_unit = last.level_unit
    return out


def aggregate_minutes(windows: Sequence[Metrics],
                      channel: str | None = None) -> Metrics:
    """Aggregate six 10 s windows (or any duration) into a minute row."""
    return aggregate_segments(windows, channel=channel)

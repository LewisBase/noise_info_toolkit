"""Additive sound exposure. Keep valid silence separate from unavailable data."""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(slots=True)
class Energy:
    integral: float = 0.0
    seconds: float = 0.0

    def add(self, value: float | None, duration: float, *,
            measured: float | None = None) -> None:
        # Only an explicit positive measurement duration can identify a silent
        # window when dB is undefined. Legacy nulls remain unknown.
        weight = duration if measured is None else measured
        if weight <= 0 or not math.isfinite(weight):
            return
        if value is None:
            if measured is None:
                return
        elif math.isfinite(value):
            self.integral += 10.0 ** (float(value) / 10.0) * weight
        else:
            return
        self.seconds += weight

    @property
    def level(self) -> float | None:
        if self.integral <= 0 or self.seconds <= 0:
            return None
        return 10.0 * math.log10(self.integral / self.seconds)


def summarize(rows) -> dict:
    """One pass over a complete range, before slicing the page."""
    energy = Energy()
    adjusted = Energy()
    units = set()
    peak_z = peak_c = dose = adjusted_dose = None
    total = 0.0
    for row in rows:
        seconds = float(row.get("duration_s") or 0)
        total += seconds
        units.add((row.get("level_unit"), row.get("calibrated")))
        weights = row.get("energy_seconds") or {}
        measured = weights.get("laeq", 0.0 if row.get("valid") is False else None)
        energy.add(row.get("laeq"), seconds, measured=measured)
        if "laeq_adjusted" in row:
            adjusted.add(row["laeq_adjusted"], seconds, measured=measured)
        for key in ("lzpeak", "lcpeak"):
            v = row.get(key)
            if v is None:
                continue
            if key == "lzpeak":
                peak_z = v if peak_z is None else max(v, peak_z)
            else:
                peak_c = v if peak_c is None else max(v, peak_c)
        if row.get("calibrated"):
            if row.get("dose_niosh") is not None:
                dose = (dose or 0.0) + row["dose_niosh"]
            if row.get("dose_niosh_adjusted") is not None:
                adjusted_dose = (adjusted_dose or 0.0) + row["dose_niosh_adjusted"]
    if len(units) > 1:
        return {"mixed_units": True, "duration_s": total}
    return {"duration_s": total, "measured_s": energy.seconds,
            "laeq": energy.level, "laeq_adjusted": adjusted.level,
            "lzpeak": peak_z, "lcpeak": peak_c, "dose_niosh": dose,
            "dose_niosh_adjusted": adjusted_dose}

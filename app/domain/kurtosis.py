# -*- coding: utf-8 -*-
"""Kurtosis calculation and kurtosis-based exposure-level adjustment.

The adjustment follows Goley et al. (2011) and the segmented scheme in
Liu et al. (2025):

    L'Aeq = LAeq + lambda * log10(beta / 3)

The default lambda = 5.4 is the human cohort value reported for the
segmented adjustment (Ear & Hearing 2025; DOI 10.1097/AUD.0000000000001674).
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

GAUSSIAN_KURTOSIS = 3.0
DEFAULT_KURTOSIS_LAMBDA = 5.4


def kurtosis_from_moments(n: int, s1: float, s2: float,
                          s3: float, s4: float) -> Optional[float]:
    """Return beta = m4 / m2^2 from raw power sums."""
    if n < 2 or not all(np.isfinite(v) for v in (s1, s2, s3, s4)):
        return None
    mu = s1 / n
    m2 = s2 / n - mu * mu
    if not np.isfinite(m2) or m2 <= 1e-30:
        return None
    m4 = s4 / n - 4.0 * mu * s3 / n + 6.0 * mu * mu * s2 / n - 3.0 * mu ** 4
    beta = m4 / (m2 * m2)
    return float(beta) if np.isfinite(beta) and beta >= 0.0 else None


def kurtosis_adjustment_db(
        kurtosis: Optional[float],
        lam: float = DEFAULT_KURTOSIS_LAMBDA) -> Optional[float]:
    """Return the dB adjustment lambda*log10(beta/3), or None if undefined."""
    if kurtosis is None:
        return None
    try:
        beta = float(kurtosis)
        value = float(lam)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(beta) or beta <= 0 or not math.isfinite(value):
        return None
    return value * math.log10(beta / GAUSSIAN_KURTOSIS)


def adjust_laeq(laeq: Optional[float],
                kurtosis: Optional[float],
                lam: float = DEFAULT_KURTOSIS_LAMBDA
                ) -> tuple[Optional[float], Optional[float], bool]:
    """Return ``(adjusted_laeq, adjustment_db, applied)``.

    When kurtosis is undefined, the original level is returned unchanged and
    ``applied`` is False; callers can still keep a complete cumulative result
    while flagging that no correction was possible.
    """
    adjustment = kurtosis_adjustment_db(kurtosis, lam)
    if laeq is None:
        return None, adjustment, False
    try:
        level = float(laeq)
    except (TypeError, ValueError):
        return None, adjustment, False
    if not math.isfinite(level):
        return None, adjustment, False
    if adjustment is None:
        return level, None, False
    return level + adjustment, adjustment, True

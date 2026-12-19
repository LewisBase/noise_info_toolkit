# -*- coding: utf-8 -*-
import math

import pytest

from app.domain.dose import calculate_dose_increment
from app.domain.kurtosis import adjust_laeq, kurtosis_adjustment_db
from app.storage.repository import Repository


def test_kurtosis_adjustment_db_uses_base10_log():
    adjustment = kurtosis_adjustment_db(10.0, 5.4)
    assert adjustment == pytest.approx(5.4 * math.log10(10.0 / 3.0))
    assert kurtosis_adjustment_db(3.0, 5.4) == pytest.approx(0.0, abs=1e-12)
    assert kurtosis_adjustment_db(None, 5.4) is None
    assert kurtosis_adjustment_db(0.0, 5.4) is None
    assert kurtosis_adjustment_db(10.0, 0.0) == pytest.approx(0.0)


def test_adjust_laeq_fallbacks_when_kurtosis_unknown():
    adjusted, adjustment, applied = adjust_laeq(90.0, None, 5.4)
    assert adjusted == 90.0
    assert adjustment is None
    assert applied is False
    assert adjust_laeq(None, 10.0, 5.4)[0] is None


def test_aggregate_minutes_applies_segmented_kurtosis_and_dose():
    row = {
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "duration_s": 60.0,
        "laeq": 90.0,
        "calibrated": True,
        "n_samples": 100,
        "s1": 0.0, "s2": 100.0, "s3": 0.0, "s4": 1000.0,
        "dose_niosh": 0.5,
    }
    result = Repository.aggregate_minutes([row], kurtosis_lambda=5.4)
    item = result[0]
    expected_adjustment = 5.4 * math.log10(10.0 / 3.0)
    assert item["beta_kurtosis"] == pytest.approx(10.0)
    assert item["kurtosis_total"] == pytest.approx(10.0)
    assert item["kurtosis_adjustment_db"] == pytest.approx(expected_adjustment)
    assert item["laeq_adjusted"] == pytest.approx(90.0 + expected_adjustment)
    assert item["kurtosis_adjustment_applied"] is True
    assert item["dose_niosh_adjusted"] == pytest.approx(
        calculate_dose_increment(90.0 + expected_adjustment, 60.0, "NIOSH"))
    assert item["cumulative_dose_niosh"] == pytest.approx(0.5)
    assert item["cumulative_dose_niosh_adjusted"] == pytest.approx(
        item["dose_niosh_adjusted"])


def test_uncalibrated_data_suppresses_adjusted_dose():
    row = {
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "duration_s": 60.0,
        "laeq": 90.0,
        "calibrated": False,
        "n_samples": 100,
        "s1": 0.0, "s2": 100.0, "s3": 0.0, "s4": 1000.0,
    }
    item = Repository.aggregate_minutes([row])[0]
    assert item["laeq_adjusted"] is not None
    assert item["kurtosis_adjustment_db"] is not None
    assert item["dose_niosh_adjusted"] is None
    assert item["cumulative_dose_niosh_adjusted"] is None

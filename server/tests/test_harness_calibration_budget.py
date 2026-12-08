"""A-03 预算误差统计核心：最近秩分位数、溢出计数与空样本拒绝。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.harness.calibration import BudgetSample, budget_error_report


def test_report_counts_overruns_and_quantiles() -> None:
    samples = [
        BudgetSample(reserved_tokens=1000, actual_tokens=800),
        BudgetSample(reserved_tokens=1000, actual_tokens=900),
        BudgetSample(reserved_tokens=1000, actual_tokens=1000),
        BudgetSample(reserved_tokens=1000, actual_tokens=1200),
        BudgetSample(reserved_tokens=1000, actual_tokens=1500),
    ]
    report = budget_error_report(samples)
    assert report["samples"] == 5
    assert report["overruns"] == 2
    assert report["overrun_rate"] == 0.4
    assert report["ratio_min"] == 0.8
    assert report["ratio_p50"] == 1.0
    assert report["ratio_p90"] == 1.5
    assert report["ratio_p95"] == 1.5
    assert report["ratio_max"] == 1.5
    assert report["abs_error_p50"] == 200.0
    assert report["abs_error_p95"] == 500.0


def test_report_rejects_empty_samples() -> None:
    with pytest.raises(ValueError, match="budget_samples_empty"):
        budget_error_report([])


def test_sample_rejects_non_positive_reservation() -> None:
    with pytest.raises(ValidationError):
        BudgetSample(reserved_tokens=0, actual_tokens=10)

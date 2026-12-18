"""Pytest entry points for masking consistency tests.

Run with:
    uv run --extra dev pytest -q
or:
    datamask test
"""

from __future__ import annotations

import pytest

from tests.masking_consistency import DATA_DIR, DATASETS, run_all


@pytest.fixture(scope="session")
def summary(tmp_path_factory):
    out = tmp_path_factory.mktemp("datamask-consistency")
    return run_all(out)


def test_data_files_exist():
    for meta in DATASETS.values():
        path = DATA_DIR / meta["file"]
        assert path.exists(), f"missing fixture: {path}"
        assert path.stat().st_size > 0


def test_datamask_closed_loop_is_exact(summary):
    for name, item in summary.items():
        closed = item["datamask_closed_loop"]
        assert closed["exact"] is True, (name, closed)
        assert closed["max_abs_diff"] == 0.0, (name, closed)


def test_pii_only_masking_is_exact(summary):
    for name, item in summary.items():
        pii = item["pii_only_masked"]
        assert pii["exact"] is True, (name, pii)
        assert pii["max_abs_diff"] == 0.0, (name, pii)


def test_full_masking_preserves_counts_but_not_exact_values(summary):
    for name, item in summary.items():
        full = item["full_masked"]
        assert full["record_count_exact"] is True, (name, full)
        assert full["value_mean_rel_diff"] > 0.01, (name, full)
        assert full["month_labels_overlap"] < full["month_labels_orig"], (name, full)

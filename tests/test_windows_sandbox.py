"""Platform boundary tests for the Windows AppContainer sandbox."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from mgiaudit import win_appcontainer
from mgiaudit.executor import CodeRejected, run_code


def test_appcontainer_is_unavailable_off_windows():
    if os.name == "nt":
        pytest.skip("POSIX-only check")
    assert win_appcontainer.available() is False
    with pytest.raises(win_appcontainer.AppContainerUnavailable):
        win_appcontainer.run_worker(
            ["python"],
            payload=b"",
            cwd=Path("."),
        )


def test_executor_rejects_appcontainer_mode_off_windows():
    if os.name == "nt":
        pytest.skip("POSIX-only check")
    with pytest.raises(CodeRejected, match="Windows"):
        run_code(
            "result = 1",
            pd.DataFrame({"a": [1]}),
            {},
            {},
            sandbox="appcontainer",
        )


def test_executor_accepts_appcontainer_in_mode_names():
    # Unknown sandbox names stay a ValueError; appcontainer is a real mode.
    if os.name == "nt":
        pytest.skip("POSIX-only check")
    with pytest.raises(ValueError, match="sandbox"):
        run_code(
            "result = 1",
            pd.DataFrame({"a": [1]}),
            {},
            {},
            sandbox="bogus",
        )

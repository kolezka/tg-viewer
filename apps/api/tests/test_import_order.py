"""api.capture and api.pipeline import each other; either may be imported first."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

APPS_DIR = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("module", ["api.capture", "api.pipeline", "api.app"])
def test_module_imports_in_a_fresh_interpreter(module):
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"], cwd=APPS_DIR, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr.strip().splitlines()[-1:]

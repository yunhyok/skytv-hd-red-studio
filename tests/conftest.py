"""Shared pytest setup: no test may touch the real user data folder, a display or a sound card."""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (os.path.join(ROOT, "src"), os.path.dirname(os.path.abspath(__file__))):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SKYTV_MPV_VO", "null")
os.environ.setdefault("SKYTV_MPV_AO", "null")
# Set before any test module imports the application (covers import-time access too).
os.environ["SKYTV_DATA_DIR"] = tempfile.mkdtemp(prefix="skytv_tests_")

SAMPLE_TS = os.path.join(ROOT, "tests", "data", "sample_2audio.ts")


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Every test gets its own empty data folder (settings, channels, schedules, recordings)."""
    d = tmp_path / "data"
    monkeypatch.setenv("SKYTV_DATA_DIR", str(d))
    return d


def libmpv_available() -> bool:
    try:
        from skytv.main_window import _prepare_libmpv_path

        _prepare_libmpv_path()
        import mpv  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


needs_libmpv = pytest.mark.skipif(not libmpv_available(), reason="libmpv is not installed")

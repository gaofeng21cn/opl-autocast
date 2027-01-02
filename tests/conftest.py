from __future__ import annotations

import os
from pathlib import Path
import sys
import pytest

os.environ.setdefault("OPL_CONFIG", "")
os.environ.setdefault("OPL_FORCE_STANDALONE_NATIVE_EXEC", "1")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_REPO_PATHS = [str(_REPO_ROOT / "runtime/workbench/scripts"), str(_REPO_ROOT / "runtime/native_helpers")]
_INSTALLED_OPL_PREFIX = os.path.normpath(str(Path.home() / ".local" / "share" / "opl"))


def _is_shadowing_installed_opl_src(entry: str) -> bool:
    if not entry:
        return False
    norm = os.path.normpath(entry)
    if norm != _INSTALLED_OPL_PREFIX and not norm.startswith(_INSTALLED_OPL_PREFIX + os.sep):
        return False
    parts = set(Path(norm).parts)
    if "site-packages" in parts or "dist-packages" in parts:
        return False
    return "site_src" in parts or "autocast" in parts


sys.path[:] = [
    *_REPO_PATHS,
    *(p for p in sys.path if p not in _REPO_PATHS and not _is_shadowing_installed_opl_src(p)),
]


@pytest.fixture(autouse=True)
def _hermetic_autocast_test_isolation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPL_CONFIG", "")
    monkeypatch.setenv("OPL_FORCE_STANDALONE_NATIVE_EXEC", "1")
    try:
        import v3_batch_lease_gate as g
        g.reset_batch_lease_gate_for_tests()
    except ImportError:
        pass
    yield
    try:
        import v3_batch_lease_gate as g
        g.reset_batch_lease_gate_for_tests()
    except ImportError:
        pass

from __future__ import annotations

import os
import pytest

os.environ.setdefault("OPL_CONFIG", "")


@pytest.fixture(autouse=True)
def _hermetic_autocast_test_isolation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPL_CONFIG", "")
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

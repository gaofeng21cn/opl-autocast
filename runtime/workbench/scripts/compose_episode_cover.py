#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backward-compatible shim delegating to `opl_cover_engine.poster_4x3`."""
from __future__ import annotations

from pathlib import Path
import sys

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from opl_cover_engine import poster_4x3 as _impl  # noqa: E402

_PRESERVE = {"__name__", "__doc__", "__package__", "__loader__", "__spec__", "__file__", "__cached__"}
for _k, _v in vars(_impl).items():
    if _k not in _PRESERVE:
        globals()[_k] = _v

if __name__ == "__main__":
    raise SystemExit(_impl.main())

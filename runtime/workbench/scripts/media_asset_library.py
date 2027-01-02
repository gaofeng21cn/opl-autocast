#!/usr/bin/env python3
"""Compatibility forwarder delegating all asset operations to shared `runtime/asset_kit`."""
from __future__ import annotations

import sys
from pathlib import Path

_RUNTIME_DIR = str(Path(__file__).resolve().parents[2])
if _RUNTIME_DIR not in sys.path:
    sys.path.insert(0, _RUNTIME_DIR)

from asset_kit import *  # noqa: F401,F403,E402
from asset_kit.core import (  # noqa: F401,E402
    _active_asset_cfg, _effective_query_style, _effective_style_spec, _is_flat_json_repo, _is_jsonl_repo,
    _resolve_opl_bin, _row_styles, _style_allowed, _supports_flag, _validate_papercut_item,
)

if __name__ == "__main__":
    raise SystemExit(main())

"""File hashing helper delegating to opl_client with stdlib fallback."""
from __future__ import annotations
from workbench_core.node_config import get_setting as _v4_cfg_get, has_setting as _v4_cfg_has
from workbench_core.native_exec import run_compat as _v4_run_cmd, check_output_compat as _v4_chk_out, NativeCommandError as _v4_cmd_err, NativeTimeoutError as _v4_timeout_err, PIPE_SENTINEL as _V4_PIPE, DEVNULL_SENTINEL as _V4_DEVNULL, STDOUT_SENTINEL as _V4_STDOUT

import hashlib
import os
from pathlib import Path
import sys


def _try_opl_sha256():
    try:
        from opl_client.helpers import sha256_file as sdk_sha256_file
        return sdk_sha256_file
    except ModuleNotFoundError:
        sdk_root = _v4_cfg_get('python_sdk_root', "").strip()
        if sdk_root:
            for cand in (Path(sdk_root) / "src", Path(sdk_root)):
                if (cand / "opl_client/__init__.py").is_file():
                    if str(cand) not in sys.path:
                        sys.path.insert(0, str(cand))
                    from opl_client.helpers import sha256_file as sdk_sha256_file
                    return sdk_sha256_file
    return None


_SDK_SHA256 = _try_opl_sha256()


def sha256_file(path: Path) -> str:
    """Hash exact file bytes via opl_client SDK or Python stdlib fallback."""
    if _SDK_SHA256 is not None:
        return _SDK_SHA256(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

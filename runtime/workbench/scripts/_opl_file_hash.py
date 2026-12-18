"""File hashing helper delegating to opl_client with stdlib fallback."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys


def _try_opl_sha256():
    try:
        from opl_client.helpers import sha256_file as sdk_sha256_file
        return sdk_sha256_file
    except ModuleNotFoundError:
        sdk_root = os.environ.get("OPL_PYTHON_SDK_ROOT", "").strip()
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

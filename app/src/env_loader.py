"""Minimal .env loader for local development.

Project-local ``.env`` values intentionally win over inherited process values.
That makes the desktop demo predictable after the user edits ``.env`` and
restarts the local service.
"""

from __future__ import annotations

import os
import tempfile
from threading import RLock
from pathlib import Path

from .network_policy import _test_mode_enabled

_ENV_WRITE_LOCK = RLock()


def _env_path(filename: str) -> Path:
    configured = os.getenv('PSY_MODEL_CONFIG_FILE') if filename == '.env' else None
    path = Path(configured or filename)
    return path if path.is_absolute() else Path.cwd() / path


def load_local_env(filename: str = ".env", *, override: bool = True) -> None:
    if _test_mode_blocks_dotenv():
        return
    env_path = _env_path(filename)
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value


def set_local_env_value(key: str, value: str, filename: str = ".env") -> None:
    set_local_env_values({key: value}, filename)


def set_local_env_values(values: dict[str, str], filename: str = ".env") -> None:
    """Replace one complete configuration atomically, preserving other entries."""
    env_path = _env_path(filename)

    with _ENV_WRITE_LOCK:
        lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
        updated = [line for line in lines if line.strip().split('=', 1)[0].strip() not in values]
        updated.extend(f"{key}={value}" for key, value in values.items())
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=env_path.parent,
                                             prefix='.model-settings-', delete=False) as output:
                temporary = Path(output.name)
                output.write('\n'.join(updated).strip() + '\n')
            temporary.replace(env_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        os.environ.update(values)


def _test_mode_blocks_dotenv() -> bool:
    """Keep ordinary pytest runs independent from a repository-root .env."""

    return _test_mode_enabled()

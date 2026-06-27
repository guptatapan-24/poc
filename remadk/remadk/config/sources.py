"""Config sources — env (``REM_AI_*`` / ``REM_OTEL_*``) and file (toml/yaml).

Each source returns a *partial* dict shaped like ``RemADKConfig``. The loader
merges them with precedence **object > file > env** (see ``loader.py``). Keeping
the source readers here means no other subsystem ever reads ``os.environ``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

try:  # tomllib is stdlib on 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore


def _put(d: Dict[str, Any], path: str, value: Any) -> None:
    """Set ``d[a][b]... = value`` for a dotted path, creating intermediate dicts."""
    keys = path.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value


# REM_AI_* env var -> dotted config path. Only env vars listed here are honoured;
# anything else is ignored (no surprise config surface).
_ENV_MAP: Dict[str, str] = {
    "REM_AI_PROVIDER": "credentials.provider",
    "REM_AI_API_KEY": "credentials.api_key",
    "REM_AI_BASE_URL": "credentials.base_url",
    "REM_AI_ENGINE": "credentials.engine",
    "REM_AI_MODEL": "credentials.model",
    "REM_AI_MODEL_HIGH": "credentials.model_high",
    "REM_AI_MODEL_MID": "credentials.model_mid",
    "REM_AI_MODEL_LOW": "credentials.model_low",
    "REM_AI_DEFAULT_LEVEL": "credentials.default_level",
    "REM_AI_TEMPERATURE": "credentials.temperature",
    "REM_OTEL_ENDPOINT": "observability.otlp_endpoint",
    "REM_OTEL_SERVICE_NAME": "observability.service_name",
    "REM_STORAGE_BACKEND": "storage.backend",
    "REM_STORAGE_URL": "storage.url",
}

_FLOAT_PATHS = {"credentials.temperature"}


def from_env(environ: Dict[str, str] | None = None) -> Dict[str, Any]:
    env = environ if environ is not None else os.environ
    out: Dict[str, Any] = {}
    for var, path in _ENV_MAP.items():
        if var in env and env[var] != "":
            val: Any = env[var]
            if path in _FLOAT_PATHS:
                try:
                    val = float(val)
                except ValueError:
                    continue
            _put(out, path, val)
    return out


def from_file(path: str | Path) -> Dict[str, Any]:
    """Load ``remadk.toml`` or ``remadk.yaml``. Missing file -> empty dict."""
    p = Path(path)
    if not p.exists():
        return {}
    text = p.read_text(encoding="utf-8")
    if p.suffix in (".toml",):
        if tomllib is None:  # pragma: no cover
            raise RuntimeError("tomllib unavailable; cannot read .toml config")
        return tomllib.loads(text)
    if p.suffix in (".yaml", ".yml"):
        import yaml  # pydantic-settings pulls pyyaml; lazy import keeps core light

        return yaml.safe_load(text) or {}
    raise ValueError(f"Unsupported config file type: {p.suffix}")


def discover_config_file(start: str | Path = ".") -> Path | None:
    """Find ``remadk.toml``/``.yaml`` in ``start`` (no upward walk — explicit)."""
    base = Path(start)
    for name in ("remadk.toml", "remadk.yaml", "remadk.yml"):
        candidate = base / name
        if candidate.exists():
            return candidate
    return None

"""``load_config`` — resolve one validated ``RemADKConfig`` from three sources.

Precedence (highest wins): **explicit object > config file > environment**.
Sources are deep-merged so a partial override (e.g. a single env var) leaves the
rest of the file/object intact.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Mapping

from .models import RemADKConfig
from .sources import discover_config_file, from_env, from_file


def _deep_merge(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``override`` onto ``base`` (override wins). Pure; returns new."""
    out = dict(base)
    for key, val in override.items():
        if key in out and isinstance(out[key], dict) and isinstance(val, Mapping):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(
    obj: RemADKConfig | Mapping[str, Any] | None = None,
    *,
    config_file: str | Path | None = None,
    environ: Dict[str, str] | None = None,
    search_dir: str | Path = ".",
) -> RemADKConfig:
    """Build a validated config. ``obj`` wins over file, which wins over env.

    - ``obj`` may be a ready ``RemADKConfig`` or a partial dict of overrides.
    - ``config_file`` explicit path; else ``remadk.toml/.yaml`` is auto-discovered.
    - ``environ`` injectable for tests; defaults to ``os.environ``.
    """
    env_layer = from_env(environ)

    file_path = Path(config_file) if config_file else discover_config_file(search_dir)
    file_layer = from_file(file_path) if file_path else {}

    if isinstance(obj, RemADKConfig):
        obj_layer: Dict[str, Any] = obj.model_dump(exclude_none=True)
    else:
        obj_layer = dict(obj or {})

    merged = _deep_merge(_deep_merge(env_layer, file_layer), obj_layer)
    return RemADKConfig.model_validate(merged)

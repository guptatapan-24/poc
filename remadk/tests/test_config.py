from pathlib import Path

from remadk.config import RemADKConfig, load_config
from remadk.config.models import CredentialsConfig


def test_env_only():
    cfg = load_config(
        environ={"REM_AI_MODEL_LOW": "m-low", "REM_AI_BASE_URL": "http://x"},
        search_dir="/nonexistent",
    )
    assert cfg.credentials.model_low == "m-low"
    assert cfg.credentials.base_url == "http://x"


def test_precedence_object_over_file_over_env(tmp_path: Path):
    f = tmp_path / "remadk.toml"
    f.write_text("[credentials]\nmodel_mid = 'file-mid'\nmodel_low = 'file-low'\n")
    cfg = load_config(
        {"credentials": {"model_low": "obj-low"}},
        config_file=f,
        environ={"REM_AI_MODEL_MID": "env-mid", "REM_AI_MODEL_LOW": "env-low"},
    )
    assert cfg.credentials.model_low == "obj-low"   # object wins
    assert cfg.credentials.model_mid == "file-mid"  # file beats env


def test_from_config_object_passthrough():
    base = RemADKConfig(credentials=CredentialsConfig(model="pinned"))
    cfg = load_config(base, environ={}, search_dir="/nonexistent")
    assert cfg.credentials.model == "pinned"

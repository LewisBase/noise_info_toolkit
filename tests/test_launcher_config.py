# -*- coding: utf-8 -*-
"""Unit tests for the launcher configuration schema (no Tk required)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "windows" / "launcher"))

import launcher_config as cfg  # noqa: E402


def test_defaults_cover_every_field(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    for field in cfg.FIELDS:
        assert field["key"] in values
    assert values["api_port"] == 8000
    assert values["ui_port"] == 8501
    assert values["retention_mode"] == "debug"
    assert values["allowed_watch_roots"] == [values["data_dir"]]
    assert values["cors_origins"] == ["http://127.0.0.1:8501",
                                      "http://localhost:8501"]


def test_build_env_writes_every_config_key(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["delete_source_after_days"] = 3.5
    text = cfg.build_env(values, tmp_path)
    env_keys = {field["env"] for field in cfg.FIELDS if field["env"]}
    for key in env_keys:
        assert f"{key}=" in text
    assert "NIT_BACKEND_URL=http://127.0.0.1:8000" in text
    assert "NIT_DELETE_SOURCE_AFTER_DAYS=3.5" in text
    # Path values are absolute with forward slashes.
    assert f"NIT_DB_PATH={(tmp_path / 'Database' / 'noise_info.db').as_posix()}" in text
    roots = json.loads(text.split("NIT_ALLOWED_WATCH_ROOTS=")[1].splitlines()[0])
    assert roots == [values["data_dir"]]


def test_build_env_follows_launcher_ports(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["api_port"] = 8100
    values["ui_port"] = 8600
    text = cfg.build_env(values, tmp_path)
    assert "NIT_PORT=8100" in text
    assert "NIT_BACKEND_URL=http://127.0.0.1:8100" in text


def test_validate_rejects_impossible_windows(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["analysis_step_s"] = 5.0
    values["read_window_s"] = 1.0
    errors = cfg.validate_values(values)
    assert any("步长" in item or "窗口" in item for item in errors)


def test_validate_rejects_persist_not_multiple(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["analysis_step_s"] = 2.0
    values["persist_window_s"] = 5.0
    assert any("整数倍" in item for item in cfg.validate_values(values))


def test_validate_rejects_same_ports(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["api_port"] = values["ui_port"] = 8000
    assert any("不能相同" in item for item in cfg.validate_values(values))


def test_validate_rejects_nonpositive_rescan_interval(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["rescan_interval_s"] = 0
    assert any("兜底全量扫描间隔" in item
               for item in cfg.validate_values(values))


def test_validate_rejects_negative_kurtosis_lambda(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["kurtosis_lambda"] = -1
    assert any("峰度校正系数" in item for item in cfg.validate_values(values))


def test_validate_rejects_negative_retention_days(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["event_retention_days"] = -1
    assert any("事件音频保留天数" in item
               for item in cfg.validate_values(values))


def test_valid_defaults_pass(tmp_path: Path) -> None:
    assert cfg.validate_values(cfg.sample_values(tmp_path)) == []


def test_coerce_types(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    by_key = {field["key"]: field for field in cfg.FIELDS}
    assert cfg.coerce(by_key["api_port"], "8010") == 8010
    assert cfg.coerce(by_key["read_window_s"], "7.5") == 7.5
    assert cfg.coerce(by_key["retention_dry_run"], "false") is False
    assert cfg.coerce(by_key["retention_mode"], "production") == "production"
    assert cfg.coerce(by_key["cors_origins"],
                      '["http://127.0.0.1:8501"]') == ["http://127.0.0.1:8501"]
    with pytest.raises(ValueError):
        cfg.coerce(by_key["api_port"], "not-a-port")
    with pytest.raises(ValueError):
        cfg.coerce(by_key["retention_mode"], "forever")


def test_load_values_merges_stored_json(tmp_path: Path) -> None:
    path = tmp_path / "config" / "launcher.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"api_port": 9000,
                                "event_pre_s": 3.0}),
                    encoding="utf-8")
    values = cfg.load_values(path, tmp_path)
    assert values["api_port"] == 9000
    assert values["event_pre_s"] == 3.0
    assert values["ui_port"] == 8501  # untouched default


def test_load_values_survives_broken_json(tmp_path: Path) -> None:
    path = tmp_path / "config" / "launcher.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert cfg.load_values(path, tmp_path)["api_port"] == 8000


def test_backend_url_uses_api_port(tmp_path: Path) -> None:
    values = cfg.sample_values(tmp_path)
    values["api_port"] = 8123
    assert cfg.backend_url(values) == "http://127.0.0.1:8123"


def test_build_env_is_read_by_app_settings(tmp_path: Path) -> None:
    """The generated .env must round-trip through app.config.Settings."""
    from app.config import Settings

    values = cfg.sample_values(tmp_path)
    values.update({
        "data_dir": str(tmp_path / "data"),
        "api_port": 8123,
        "ui_port": 8623,
        "read_window_s": 5.0,
        "analysis_step_s": 1.0,
        "persist_window_s": 5.0,
        "retention_mode": "production",
        "retention_dry_run": True,
        "operator_key": "op-secret",
        "allowed_watch_roots": [str(tmp_path / "data")],
    })
    env_path = tmp_path / ".env"
    env_path.write_text(cfg.build_env(values, tmp_path), encoding="utf-8")

    settings = Settings(_env_file=env_path)
    assert settings.port == 8123
    assert settings.backend_url == "http://127.0.0.1:8123"
    assert settings.watch_dir == Path(values["data_dir"]).resolve()
    assert settings.db_path == (tmp_path / "Database" / "noise_info.db").resolve()
    assert settings.read_window_s == 5.0
    assert settings.persist_window_s == 5.0
    assert settings.retention_mode == "production"
    assert settings.retention_dry_run is True
    assert settings.operator_api_key == "op-secret"
    assert settings.allowed_watch_roots == [(tmp_path / "data").resolve()]
    assert settings.cors_origins == ["http://127.0.0.1:8623",
                                     "http://localhost:8623"]
    assert settings.api_role("op-secret") == "operator"


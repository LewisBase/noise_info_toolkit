# -*- coding: utf-8 -*-
"""Schema-driven configuration for the portable launcher.

Kept free of Tk imports so it can be unit-tested and reused: the launcher UI is
generated from ``FIELDS`` and ``.env`` is rendered by :func:`build_env`.

Every key written to ``.env`` (see ``.env.example`` and ``app.config.Settings``)
is declared here.  A few launcher-only settings (``ui_port``, ``start_browser``)
are stored in ``config/launcher.json`` only.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

GROUPS = ("基本", "目录", "处理", "事件", "留存与导出", "安全与网络")


def _default_data_dir(root: Path) -> str:
    return "D:/NoiseData" if Path("D:/").exists() else str(root / "NoiseData")


def _default_cors(values: dict[str, Any]) -> list[str]:
    port = int(values.get("ui_port") or 8501)
    return [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]


def _default_roots(values: dict[str, Any]) -> list[str]:
    data = values.get("data_dir")
    return [data] if data else []


FIELDS: tuple[dict[str, Any], ...] = (
    # ---------------- 基本 ----------------
    {"key": "data_dir", "env": "NIT_WATCH_DIR", "label": "监控数据目录",
     "kind": "path", "browse": "dir", "group": "基本",
     "hint": "TDMS 文件所在目录", "default_root": "audio_files"},
    {"key": "api_port", "env": "NIT_PORT", "label": "后端端口",
     "kind": "port", "group": "基本", "hint": "FastAPI 监听端口",
     "default": 8000},
    {"key": "ui_port", "env": None, "label": "前端端口",
     "kind": "port", "group": "基本", "hint": "Streamlit 端口",
     "default": 8501},
    {"key": "host", "env": "NIT_HOST", "label": "监听地址",
     "kind": "text", "group": "基本",
     "hint": "默认 127.0.0.1，只允许本机访问", "default": "127.0.0.1"},
    {"key": "timezone", "env": "NIT_TIMEZONE", "label": "显示时区",
     "kind": "text", "group": "基本", "hint": "例如 Asia/Shanghai",
     "default": "Asia/Shanghai"},
    {"key": "start_browser", "env": None, "label": "启动后打开浏览器",
     "kind": "bool", "group": "基本", "hint": "仅启动器自身使用",
     "default": True},

    # ---------------- 目录 ----------------
    {"key": "db_path", "env": "NIT_DB_PATH", "label": "数据库文件",
     "kind": "path", "browse": "save", "group": "目录",
     "default_root": "Database/noise_info.db"},
    {"key": "log_dir", "env": "NIT_LOG_DIR", "label": "日志目录",
     "kind": "path", "browse": "dir", "group": "目录",
     "default_root": "log"},
    {"key": "event_dir", "env": "NIT_EVENT_DIR", "label": "事件音频目录",
     "kind": "path", "browse": "dir", "group": "目录",
     "default_root": "audio_events"},
    {"key": "export_dir", "env": "NIT_EXPORT_DIR", "label": "导出目录",
     "kind": "path", "browse": "dir", "group": "目录",
     "default_root": "exports"},
    {"key": "temp_dir", "env": "NIT_TEMP_DIR", "label": "临时目录",
     "kind": "path", "browse": "dir", "group": "目录",
     "default_root": "temp"},
    {"key": "trash_dir", "env": "NIT_TRASH_DIR", "label": "回收站目录",
     "kind": "path", "browse": "dir", "group": "目录",
     "default_root": "trash"},

    # ---------------- 处理 ----------------
    {"key": "read_window_s", "env": "NIT_READ_WINDOW_S", "label": "读取窗口 (s)",
     "kind": "float", "group": "处理", "default": 10.0,
     "hint": "0 < 步长 <= 窗口 <= 60"},
    {"key": "analysis_step_s", "env": "NIT_ANALYSIS_STEP_S", "label": "分析步长 (s)",
     "kind": "float", "group": "处理", "default": 1.0},
    {"key": "persist_window_s", "env": "NIT_PERSIST_WINDOW_S", "label": "入库窗口 (s)",
     "kind": "float", "group": "处理", "default": 10.0,
     "hint": "必须是分析步长的整数倍"},
    {"key": "band_order", "env": "NIT_BAND_ORDER", "label": "倍频程滤波器阶数",
     "kind": "int", "group": "处理", "default": 4},
    {"key": "stable_seconds", "env": "NIT_STABLE_SECONDS", "label": "文件稳定等待 (s)",
     "kind": "float", "group": "处理", "default": 2.0,
     "hint": "文件大小/时间不再变化后开始处理"},
    {"key": "rescan_interval_s", "env": "NIT_RESCAN_INTERVAL_S",
     "label": "兜底全量扫描间隔 (s)", "kind": "float", "group": "处理",
     "default": 300.0,
     "hint": "即使 watchdog 正常也定期重扫，补漏并重试队列溢出文件"},
    {"key": "kurtosis_lambda", "env": "NIT_KURTOSIS_LAMBDA",
     "label": "峰度校正系数 λ", "kind": "float", "group": "处理",
     "default": 5.4,
     "hint": "分段校正：LAeq' = LAeq + λ·log10(β/3)；论文默认 5.4"},
    {"key": "tdms_fallback_fs", "env": "NIT_TDMS_FALLBACK_FS", "label": "TDMS 回退采样率",
     "kind": "int", "group": "处理", "default": 48000,
     "hint": "文件缺少采样率属性时使用"},
    {"key": "max_file_bytes", "env": "NIT_MAX_FILE_BYTES", "label": "最大文件字节数",
     "kind": "int", "group": "处理", "default": 20 * 1024 ** 3},
    {"key": "event_audio_subtype", "env": "NIT_EVENT_AUDIO_SUBTYPE",
     "label": "事件音频编码", "kind": "text", "group": "处理",
     "default": "FLOAT", "hint": "FLOAT / PCM_16 等 soundfile 子类型"},

    # ---------------- 事件 ----------------
    {"key": "event_pre_s", "env": "NIT_EVENT_PRE_S", "label": "事件前置 (s)",
     "kind": "float", "group": "事件", "default": 5.0},
    {"key": "event_post_s", "env": "NIT_EVENT_POST_S", "label": "事件后置 (s)",
     "kind": "float", "group": "事件", "default": 10.0},
    {"key": "event_max_s", "env": "NIT_EVENT_MAX_S", "label": "事件最长 (s)",
     "kind": "float", "group": "事件", "default": 60.0,
     "hint": "必须 >= 前置 + 后置"},
    {"key": "event_min_gap_s", "env": "NIT_EVENT_MIN_GAP_S", "label": "事件最小间隔 (s)",
     "kind": "float", "group": "事件", "default": 2.0},

    # ---------------- 留存与导出 ----------------
    {"key": "retention_mode", "env": "NIT_RETENTION_MODE", "label": "留存模式",
     "kind": "choice", "choices": ("debug", "production"), "group": "留存与导出",
     "default": "debug", "hint": "debug 不删除任何音频"},
    {"key": "delete_source_after_days", "env": "NIT_DELETE_SOURCE_AFTER_DAYS",
     "label": "原始音频保留天数", "kind": "float", "group": "留存与导出",
     "default": 7.0},
    {"key": "event_retention_days", "env": "NIT_EVENT_RETENTION_DAYS",
     "label": "事件音频保留天数", "kind": "float", "group": "留存与导出",
     "default": 365.0},
    {"key": "retention_dry_run", "env": "NIT_RETENTION_DRY_RUN",
     "label": "留存演练（不真删）", "kind": "bool", "group": "留存与导出",
     "default": True},
    {"key": "auto_export_on_stop", "env": "NIT_AUTO_EXPORT_ON_STOP",
     "label": "停止监测自动导出 CSV", "kind": "bool", "group": "留存与导出",
     "default": True},

    # ---------------- 安全与网络 ----------------
    {"key": "operator_key", "env": "NIT_OPERATOR_API_KEY", "label": "Operator Key",
     "kind": "password", "group": "安全与网络"},
    {"key": "calibrator_key", "env": "NIT_CALIBRATOR_API_KEY",
     "label": "Calibrator Key", "kind": "password", "group": "安全与网络"},
    {"key": "admin_key", "env": "NIT_ADMIN_API_KEY", "label": "Admin Key",
     "kind": "password", "group": "安全与网络"},
    {"key": "api_key", "env": "NIT_API_KEY", "label": "旧版 Admin Key",
     "kind": "password", "group": "安全与网络",
     "hint": "兼容旧版，建议留空"},
    {"key": "require_calibration", "env": "NIT_REQUIRE_CALIBRATION",
     "label": "必须校准后才能测量", "kind": "bool", "group": "安全与网络",
     "default": True},
    {"key": "allowed_watch_roots", "env": "NIT_ALLOWED_WATCH_ROOTS",
     "label": "目录白名单 (JSON)", "kind": "json", "group": "安全与网络",
     "default_values": _default_roots, "hint": "空数组 = 不限制，仅限调试"},
    {"key": "cors_origins", "env": "NIT_CORS_ORIGINS", "label": "CORS 来源 (JSON)",
     "kind": "json", "group": "安全与网络", "default_values": _default_cors},
)


def sample_values(root: Path | str) -> dict[str, Any]:
    """Return the default value for every field."""
    root = Path(root)
    values: dict[str, Any] = {}
    for field in FIELDS:
        key = field["key"]
        if key == "data_dir":
            values[key] = _default_data_dir(root)
        elif "default_root" in field:
            values[key] = str(root / field["default_root"])
        elif "default_values" in field:
            continue  # second pass: depends on other values
        elif "default" in field:
            values[key] = field["default"]
        elif field["kind"] == "bool":
            values[key] = False
        else:
            values[key] = ""
    for field in FIELDS:
        if "default_values" in field:
            values[field["key"]] = field["default_values"](values)
    return values


def load_values(path: Path, root: Path | str) -> dict[str, Any]:
    """Merge ``config/launcher.json`` over the schema defaults."""
    values = sample_values(root)
    path = Path(path)
    if path.is_file():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if isinstance(stored, dict):
            for field in FIELDS:
                key = field["key"]
                if key in stored:
                    values[key] = stored[key]
    return values


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "是"):
        return True
    if text in ("0", "false", "no", "off", "否", ""):
        return False
    raise ValueError(f"无法识别布尔值: {value!r}")


def coerce(field: dict[str, Any], raw: Any) -> Any:
    """Convert one raw UI/JSON value to the typed value for ``field``."""
    kind = field["kind"]
    if kind == "bool":
        return _as_bool(raw)
    if kind in ("int", "port"):
        text = str(raw).strip()
        if not text:
            raise ValueError("不能为空")
        return int(text)
    if kind == "float":
        text = str(raw).strip()
        if not text:
            raise ValueError("不能为空")
        return float(text)
    if kind == "choice":
        text = str(raw).strip()
        if text not in field["choices"]:
            raise ValueError(f"必须是 {'/'.join(field['choices'])}")
        return text
    if kind == "json":
        if isinstance(raw, (list, tuple)):
            return [str(item) for item in raw]
        text = str(raw).strip()
        if not text:
            return []
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("必须是 JSON 数组")
        return [str(item) for item in parsed]
    if kind == "path":
        text = str(raw).strip()
        if not text:
            raise ValueError("不能为空")
        return text.replace("\\", "/")
    return str(raw).strip()


def validate_values(values: dict[str, Any]) -> list[str]:
    """Return human-readable problems; empty list means the config is valid."""
    errors: list[str] = []
    if not values.get("data_dir"):
        errors.append("监控数据目录不能为空")
    for key, label in (("api_port", "后端端口"), ("ui_port", "前端端口")):
        port = values.get(key)
        if not isinstance(port, int) or not 1 <= port <= 65535:
            errors.append(f"{label}必须在 1-65535 之间")
    if values.get("api_port") == values.get("ui_port"):
        errors.append("后端端口和前端端口不能相同")
    for key, label in (("read_window_s", "读取窗口"),
                       ("analysis_step_s", "分析步长"),
                       ("persist_window_s", "入库窗口"),
                       ("rescan_interval_s", "兜底全量扫描间隔")):
        value = values.get(key)
        if not isinstance(value, (int, float)) or value <= 0:
            errors.append(f"{label}必须大于 0")
    step = values.get("analysis_step_s") or 0
    window = values.get("read_window_s") or 0
    persist = values.get("persist_window_s") or 0
    if step and window and step > window:
        errors.append("分析步长不能大于读取窗口")
    if window > 60:
        errors.append("读取窗口不能超过 60 秒")
    if step and persist:
        ratio = persist / step
        if abs(ratio - round(ratio)) > 1e-9:
            errors.append("入库窗口必须是分析步长的整数倍")
    for key, label in (("event_pre_s", "事件前置"),
                       ("event_post_s", "事件后置"),
                       ("event_min_gap_s", "事件最小间隔")):
        if values.get(key, 0) < 0:
            errors.append(f"{label}不能为负数")
    if values.get("event_max_s", 0) < (values.get("event_pre_s", 0)
                                       + values.get("event_post_s", 0)):
        errors.append("事件最长必须 >= 前置 + 后置")
    if values.get("retention_mode") not in ("debug", "production"):
        errors.append("留存模式必须是 debug 或 production")
    if values.get("tdms_fallback_fs", 0) <= 0:
        errors.append("TDMS 回退采样率必须大于 0")
    if values.get("band_order", 0) < 1:
        errors.append("倍频程滤波器阶数必须 >= 1")
    if values.get("kurtosis_lambda", 0) < 0:
        errors.append("峰度校正系数 λ 不能为负数")
    for key, label in (("delete_source_after_days", "原始音频保留天数"),
                       ("event_retention_days", "事件音频保留天数")):
        if values.get(key, 0) < 0:
            errors.append(f"{label}不能为负数")
    if values.get("max_file_bytes", 0) <= 0:
        errors.append("最大文件字节数必须大于 0")
    if not values.get("timezone"):
        errors.append("显示时区不能为空")
    for key, label in (("allowed_watch_roots", "目录白名单"),
                       ("cors_origins", "CORS 来源")):
        if not isinstance(values.get(key), list):
            errors.append(f"{label}必须是 JSON 数组")
    if not str(values.get("host") or "").strip():
        errors.append("监听地址不能为空")
    return errors


def backend_url(values: dict[str, Any]) -> str:
    """Client URL used by the launcher; the API always binds locally."""
    return f"http://127.0.0.1:{int(values.get('api_port') or 8000)}"


def sync_derived(values: dict[str, Any]) -> dict[str, Any]:
    """Keep the default-shaped CORS list in step with the UI port.

    Entries such as ``https://noise.example`` or extra origins are treated as
    custom and left untouched.
    """
    values = dict(values)
    ui = int(values.get("ui_port") or 8501)
    cors = list(values.get("cors_origins") or [])
    if (len(cors) == 2
            and str(cors[0]).startswith("http://127.0.0.1:")
            and str(cors[1]) == "http://localhost:"
            + str(cors[0]).rsplit(":", 1)[-1]):
        values["cors_origins"] = [f"http://127.0.0.1:{ui}",
                                  f"http://localhost:{ui}"]
    return values


def _posix(path: Path) -> str:
    return str(Path(path).resolve()).replace("\\", "/")


def _resolve(path_text: str, root: Path) -> Path:
    path = Path(path_text)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def build_env(values: dict[str, Any], root: Path | str) -> str:
    """Render the full ``.env`` (comments + one line per setting)."""
    values = sync_derived(values)
    root = Path(root)
    lines = [
        "# Noise Info Toolkit field configuration",
        "# Generated by NoiseToolkit.exe; restart the services after editing.",
    ]
    group = None
    for field in FIELDS:
        env = field.get("env")
        if not env:
            continue
        if field["group"] != group:
            group = field["group"]
            lines.extend(["", f"# ---- {group} ----"])
        key = field["key"]
        value = values.get(key)
        kind = field["kind"]
        if kind == "path":
            value = _posix(_resolve(str(value or ""), root))
        elif kind == "json":
            value = json.dumps([str(item) for item in (value or [])],
                               ensure_ascii=False)
        elif kind == "bool":
            value = "true" if value else "false"
        elif kind in ("int", "port"):
            value = str(int(value))
        elif kind == "float":
            value = repr(float(value))
        else:
            value = "" if value is None else str(value)
        lines.append(f"{env}={value}")

    lines.append(f"NIT_BACKEND_URL={backend_url(values)}")
    return "\n".join(lines) + "\n"

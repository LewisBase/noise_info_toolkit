# -*- coding: utf-8 -*-
"""Small Windows launcher for the portable Noise Toolkit directory.

This module intentionally uses only the Python standard library (Tkinter,
subprocess, urllib).  It is packaged with PyInstaller, but Streamlit and
FastAPI are *not* imported by the launcher: they run as child processes using
the portable runtime.  The browser displays the normal Streamlit page.

Layout expected next to NoiseToolkit.exe:

    runtime/python.exe
    runtime/Lib/site-packages/...
    app/...
    config/launcher.json
    .env
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


APP_NAME = "Noise Toolkit"
DEFAULT_API_PORT = 8000
DEFAULT_UI_PORT = 8501


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def default_config(root: Path) -> dict:
    data = Path("D:/NoiseData") if Path("D:/").exists() else root / "NoiseData"
    return {
        "data_dir": str(data),
        "api_port": DEFAULT_API_PORT,
        "ui_port": DEFAULT_UI_PORT,
        "operator_key": "",
        "calibrator_key": "",
        "admin_key": "",
        "fallback_fs": 48000,
        "retention_mode": "debug",
        "start_browser": True,
    }


class Launcher:
    def __init__(self, root: Path):
        self.root = root
        self.config_path = root / "config" / "launcher.json"
        self.config = self._load_config()
        self.backend: subprocess.Popen | None = None
        self.frontend: subprocess.Popen | None = None
        self.log_dir = root / "log"
        self.backend_log = self.log_dir / "launcher-backend.log"
        self.frontend_log = self.log_dir / "launcher-frontend.log"
        self._stop_requested = False

        self.window = tk.Tk()
        self.window.title(APP_NAME)
        self.window.geometry("720x500")
        self.window.minsize(640, 420)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._build_ui()
        if not self.config_path.exists():
            self.window.after(200, self.open_settings)

    # ---------------- config ----------------
    def _load_config(self) -> dict:
        data = default_config(self.root)
        if self.config_path.exists():
            try:
                stored = json.loads(self.config_path.read_text(encoding="utf-8"))
                data.update(stored)
            except Exception:
                pass
        return data

    def save_config(self) -> bool:
        try:
            self.config["data_dir"] = self.data_var.get().strip()
            self.config["api_port"] = int(self.api_var.get())
            self.config["ui_port"] = int(self.ui_var.get())
            self.config["operator_key"] = self.operator_var.get().strip()
            self.config["calibrator_key"] = self.calibrator_var.get().strip()
            self.config["admin_key"] = self.admin_var.get().strip()
            self.config["fallback_fs"] = int(self.fs_var.get())
            self.config["retention_mode"] = self.retention_var.get()
            self.config["start_browser"] = bool(self.browser_var.get())
            if not self.config["data_dir"]:
                raise ValueError("数据目录不能为空")
            Path(self.config["data_dir"]).mkdir(parents=True, exist_ok=True)
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2),
                encoding="utf-8")
            self._write_env()
            self._set_status("配置已保存")
            return True
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"保存配置失败：{exc}")
            return False

    def _write_env(self) -> None:
        data = Path(self.config["data_dir"]).resolve()
        api = int(self.config["api_port"])
        ui = int(self.config["ui_port"])
        lines = [
            f"NIT_WATCH_DIR={data.as_posix()}",
            f"NIT_DB_PATH={(self.root / 'Database' / 'noise_info.db').as_posix()}",
            f"NIT_EVENT_DIR={(self.root / 'audio_events').as_posix()}",
            f"NIT_EXPORT_DIR={(self.root / 'exports').as_posix()}",
            f"NIT_LOG_DIR={(self.root / 'log').as_posix()}",
            f"NIT_TEMP_DIR={(self.root / 'temp').as_posix()}",
            f"NIT_TRASH_DIR={(self.root / 'trash').as_posix()}",
            "NIT_HOST=127.0.0.1",
            f"NIT_PORT={api}",
            f"NIT_BACKEND_URL=http://127.0.0.1:{api}",
            f"NIT_ALLOWED_WATCH_ROOTS=[\"{data.as_posix()}\"]",
            f"NIT_RETENTION_MODE={self.config['retention_mode']}",
            "NIT_RETENTION_DRY_RUN=true",
            "NIT_AUTO_EXPORT_ON_STOP=true",
            f"NIT_TDMS_FALLBACK_FS={int(self.config['fallback_fs'])}",
            f"NIT_CORS_ORIGINS=[\"http://127.0.0.1:{ui}\",\"http://localhost:{ui}\"]",
            f"NIT_OPERATOR_API_KEY={self.config.get('operator_key', '')}",
            f"NIT_CALIBRATOR_API_KEY={self.config.get('calibrator_key', '')}",
            f"NIT_ADMIN_API_KEY={self.config.get('admin_key', '')}",
        ]
        (self.root / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---------------- UI ----------------
    def _build_ui(self) -> None:
        frame = ttk.Frame(self.window, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="噪声信息工具箱", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(frame, text="便携式启动器 · 页面在浏览器中打开").pack(anchor="w", pady=(0, 12))

        grid = ttk.Frame(frame)
        grid.pack(fill=tk.X)
        self.data_var = tk.StringVar(value=self.config["data_dir"])
        self.api_var = tk.StringVar(value=str(self.config["api_port"]))
        self.ui_var = tk.StringVar(value=str(self.config["ui_port"]))
        self.operator_var = tk.StringVar(value=self.config.get("operator_key", ""))
        self.calibrator_var = tk.StringVar(value=self.config.get("calibrator_key", ""))
        self.admin_var = tk.StringVar(value=self.config.get("admin_key", ""))
        self.fs_var = tk.StringVar(value=str(self.config.get("fallback_fs", 48000)))
        self.retention_var = tk.StringVar(value=self.config.get("retention_mode", "debug"))
        self.browser_var = tk.BooleanVar(value=self.config.get("start_browser", True))

        rows = [
            ("监控数据目录", self.data_var, "browse"),
            ("后端端口", self.api_var, None),
            ("前端端口", self.ui_var, None),
            ("TDMS 回退采样率", self.fs_var, None),
            ("Operator Key", self.operator_var, None),
            ("Calibrator Key", self.calibrator_var, None),
            ("Admin Key", self.admin_var, None),
        ]
        for row, (label, var, action) in enumerate(rows):
            ttk.Label(grid, text=label).grid(row=row, column=0, sticky="w", pady=3)
            entry = ttk.Entry(grid, textvariable=var, show="*" if "Key" in label else "")
            entry.grid(row=row, column=1, sticky="ew", padx=8, pady=3)
            if action == "browse":
                ttk.Button(grid, text="浏览…", command=self.browse_data,
                           width=8).grid(row=row, column=2)
        ttk.Label(grid, text="留存模式").grid(row=len(rows), column=0, sticky="w", pady=3)
        ttk.Combobox(grid, textvariable=self.retention_var,
                     values=["debug", "production"], state="readonly",
                     width=12).grid(row=len(rows), column=1, sticky="w", padx=8)
        ttk.Checkbutton(grid, text="启动后打开浏览器",
                        variable=self.browser_var).grid(
            row=len(rows) + 1, column=1, sticky="w", padx=8, pady=3)
        grid.columnconfigure(1, weight=1)

        actions = ttk.Frame(frame)
        actions.pack(fill=tk.X, pady=(12, 4))
        ttk.Button(actions, text="保存配置", command=self.save_config).pack(side=tk.LEFT)
        ttk.Button(actions, text="启动", command=self.start).pack(side=tk.LEFT, padx=6)
        ttk.Button(actions, text="停止", command=self.stop).pack(side=tk.LEFT)
        ttk.Button(actions, text="打开页面", command=self.open_page).pack(side=tk.LEFT, padx=6)
        ttk.Button(actions, text="查看日志", command=self.show_logs).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="未启动")
        ttk.Label(frame, textvariable=self.status_var,
                  foreground="#1f6f43").pack(anchor="w", pady=(10, 4))
        ttk.Label(
            frame,
            text=("首次使用请保存配置。API Key 留空仅适用于本机调试；"
                  "现场部署请设置随机 Key。"),
            wraplength=660, foreground="#666666").pack(anchor="w", pady=(4, 0))

    def browse_data(self) -> None:
        selected = filedialog.askdirectory(
            title="选择监控数据目录",
            initialdir=self.data_var.get() or str(self.root))
        if selected:
            self.data_var.set(selected)

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def open_settings(self) -> None:
        """First-run configuration wizard (one page, no .env editing)."""
        wizard = tk.Toplevel(self.window)
        wizard.title("首次配置向导")
        wizard.geometry("660x520")
        wizard.transient(self.window)
        wizard.grab_set()
        frame = ttk.Frame(wizard, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="首次配置",
                  font=("Segoe UI", 15, "bold")).pack(anchor="w")
        ttk.Label(frame, text=("设置数据目录、端口和 API Key。"
                               "保存后会生成 .env，随后可以点击启动。"),
                  wraplength=600).pack(anchor="w", pady=(2, 12))

        values = {
            "data_dir": tk.StringVar(value=self.config["data_dir"]),
            "api_port": tk.StringVar(value=str(self.config["api_port"])),
            "ui_port": tk.StringVar(value=str(self.config["ui_port"])),
            "operator_key": tk.StringVar(value=self.config.get("operator_key", "")),
            "calibrator_key": tk.StringVar(value=self.config.get("calibrator_key", "")),
            "admin_key": tk.StringVar(value=self.config.get("admin_key", "")),
            "fallback_fs": tk.StringVar(value=str(self.config.get("fallback_fs", 48000))),
            "retention_mode": tk.StringVar(value=self.config.get("retention_mode", "debug")),
        }
        grid = ttk.Frame(frame)
        grid.pack(fill=tk.X)
        labels = [
            ("监控数据目录", "data_dir"),
            ("后端端口", "api_port"),
            ("前端端口", "ui_port"),
            ("TDMS 回退采样率", "fallback_fs"),
            ("Operator Key（可空）", "operator_key"),
            ("Calibrator Key（可空）", "calibrator_key"),
            ("Admin Key（可空）", "admin_key"),
        ]
        for row, (label, key) in enumerate(labels):
            ttk.Label(grid, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(grid, textvariable=values[key],
                      show="*" if "Key" in label else "").grid(
                row=row, column=1, sticky="ew", padx=8, pady=3)
        ttk.Label(grid, text="留存模式").grid(row=len(labels), column=0,
                                              sticky="w", pady=3)
        ttk.Combobox(grid, textvariable=values["retention_mode"],
                     values=["debug", "production"], state="readonly").grid(
            row=len(labels), column=1, sticky="w", padx=8)
        grid.columnconfigure(1, weight=1)

        def choose_dir() -> None:
            chosen = filedialog.askdirectory(
                title="选择监控数据目录",
                initialdir=values["data_dir"].get() or str(self.root))
            if chosen:
                values["data_dir"].set(chosen)

        ttk.Button(frame, text="浏览数据目录…", command=choose_dir).pack(
            anchor="w", pady=(12, 4))
        warn = ttk.Label(
            frame,
            text=("API Key 全部留空 = 本机无认证调试模式；"
                  "现场部署请设置至少一个随机 Key。"),
            foreground="#a15c00", wraplength=600)
        warn.pack(anchor="w", pady=(4, 10))

        def save_and_close() -> None:
            self.data_var.set(values["data_dir"].get())
            self.api_var.set(values["api_port"].get())
            self.ui_var.set(values["ui_port"].get())
            self.operator_var.set(values["operator_key"].get())
            self.calibrator_var.set(values["calibrator_key"].get())
            self.admin_var.set(values["admin_key"].get())
            self.fs_var.set(values["fallback_fs"].get())
            self.retention_var.set(values["retention_mode"].get())
            if self.save_config():
                wizard.destroy()

        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(buttons, text="保存配置", command=save_and_close).pack(side=tk.LEFT)
        ttk.Button(buttons, text="取消", command=wizard.destroy).pack(
            side=tk.LEFT, padx=6)

    # ---------------- process control ----------------
    def _python(self) -> Path:
        candidates = [
            self.root / "runtime" / "python.exe",
            self.root / ".venv" / "Scripts" / "python.exe",
        ]
        for path in candidates:
            if path.is_file():
                return path
        if not getattr(sys, "frozen", False):
            return Path(sys.executable)
        raise FileNotFoundError(
            "找不到便携 Python：runtime/python.exe 或 .venv/Scripts/python.exe")

    def _port_busy(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            return sock.connect_ex(("127.0.0.1", port)) == 0

    def start(self) -> None:
        if self.backend and self.backend.poll() is None:
            messagebox.showinfo(APP_NAME, "服务已经在运行。")
            return
        if not self.save_config():
            return
        api = int(self.config["api_port"])
        ui = int(self.config["ui_port"])
        for port, name in ((api, "后端"), (ui, "前端")):
            if self._port_busy(port):
                messagebox.showerror(APP_NAME, f"{name}端口 {port} 已被占用。")
                return
        try:
            python = self._python()
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(self.root)
        env["PYTHONUTF8"] = "1"
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.backend = subprocess.Popen(
                [str(python), "-m", "uvicorn", "app.api.app:app",
                 "--host", "127.0.0.1", "--port", str(api), "--workers", "1"],
                cwd=str(self.root), env=env,
                stdout=open(self.backend_log, "ab"),
                stderr=subprocess.STDOUT, **kwargs)
            self.frontend = subprocess.Popen(
                [str(python), "-m", "streamlit", "run",
                 "app/web/streamlit_app.py",
                 "--global.developmentMode=false",
                 "--server.address", "127.0.0.1",
                 "--server.port", str(ui), "--server.headless=true",
                 "--browser.gatherUsageStats=false"],
                cwd=str(self.root), env=env,
                stdout=open(self.frontend_log, "ab"),
                stderr=subprocess.STDOUT, **kwargs)
        except Exception as exc:
            self.stop()
            messagebox.showerror(APP_NAME, f"启动失败：{exc}")
            return
        self._set_status(f"启动中… API {api} / UI {ui}")
        threading.Thread(target=self._wait_ready, daemon=True).start()

    def _wait_ready(self) -> None:
        api = int(self.config["api_port"])
        ui = int(self.config["ui_port"])
        url = f"http://127.0.0.1:{api}/health/ready"
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.backend and self.backend.poll() is not None:
                self.window.after(0, lambda: self._set_status("后端已退出，请查看日志"))
                return
            try:
                with urllib.request.urlopen(url, timeout=1) as response:
                    if response.status == 200:
                        self.window.after(0, lambda: self._set_status(
                            f"运行中 · http://127.0.0.1:{ui}"))
                        if self.config.get("start_browser", True):
                            webbrowser.open(f"http://127.0.0.1:{ui}")
                        return
            except Exception:
                pass
            time.sleep(1)
        self.window.after(0, lambda: self._set_status("启动超时，请查看日志"))

    def stop(self) -> None:
        for process in (self.frontend, self.backend):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        self.frontend = None
        self.backend = None
        if hasattr(self, "status_var"):
            self._set_status("已停止")

    def open_page(self) -> None:
        webbrowser.open(f"http://127.0.0.1:{int(self.config['ui_port'])}")

    def show_logs(self) -> None:
        text = []
        for path in (self.backend_log, self.frontend_log):
            if path.exists():
                text.append(f"===== {path.name} =====")
                text.extend(path.read_text(encoding="utf-8", errors="replace")
                            .splitlines()[-80:])
        messagebox.showinfo(APP_NAME, "\n".join(text)[-6000:] or "暂无日志")

    def close(self) -> None:
        self._stop_requested = True
        self.stop()
        self.window.destroy()

    def run(self) -> None:
        self.window.mainloop()


def main() -> int:
    try:
        Launcher(app_root()).run()
        return 0
    except Exception as exc:
        # A frozen windowed EXE has no console; write a startup log beside it.
        try:
            root = app_root()
            root.mkdir(parents=True, exist_ok=True)
            (root / "launcher-error.log").write_text(
                f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

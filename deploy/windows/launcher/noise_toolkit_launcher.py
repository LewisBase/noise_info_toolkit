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
import tomllib
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from launcher_config import (FIELDS, GROUPS, backend_url, build_env, coerce,
                             load_values, sample_values, sync_derived,
                             validate_values)


APP_NAME = "Noise Toolkit"
DEFAULT_API_PORT = 8000
DEFAULT_UI_PORT = 8501


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


class Launcher:
    def __init__(self, root: Path):
        self.root = root
        self.config_path = root / "config" / "launcher.json"
        self.env_path = root / ".env"
        self.had_config = self.config_path.exists()
        self.values = load_values(self.config_path, root)
        self._last_ui_port = int(self.values.get("ui_port") or DEFAULT_UI_PORT)
        self.vars: dict[str, tk.Variable] = {}
        self.backend: subprocess.Popen | None = None
        self.frontend: subprocess.Popen | None = None
        self.log_dir = root / "log"
        self.backend_log = self.log_dir / "launcher-backend.log"
        self.frontend_log = self.log_dir / "launcher-frontend.log"
        self._stop_requested = False

        self.window = tk.Tk()
        with (root / "pyproject.toml").open("rb") as project:
            version = tomllib.load(project)["project"]["version"]
        self.window.title(f"{APP_NAME} {version}")
        self.window.geometry("960x720")
        self.window.minsize(820, 600)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._build_ui()
        if not self.had_config:
            self._set_status("首次使用：请检查配置后点击“保存配置”，再点击“启动”")

    # ---------------- config ----------------
    def _coerce_all(self) -> tuple[dict, list[str]]:
        values: dict = {}
        errors: list[str] = []
        for field in FIELDS:
            key = field["key"]
            try:
                values[key] = coerce(field, self.vars[key].get())
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                errors.append(f"{field['label']}：{exc}")
        if not errors:
            errors.extend(validate_values(values))
        return values, errors

    def save_config(self, quiet: bool = False) -> bool:
        values, errors = self._coerce_all()
        if errors:
            messagebox.showerror(APP_NAME, "配置有误：\n\n" + "\n".join(errors))
            return False
        values = sync_derived(values)
        try:
            data_dir = Path(str(values["data_dir"])).expanduser()
            if not data_dir.is_absolute():
                data_dir = self.root / data_dir
            data_dir.mkdir(parents=True, exist_ok=True)
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(
                json.dumps(values, ensure_ascii=False, indent=2,
                           default=str),
                encoding="utf-8")
            self.env_path.write_text(build_env(values, self.root),
                                     encoding="utf-8")
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存配置失败：{exc}")
            return False
        self.values = values
        self._refresh_derived()
        if not quiet:
            self._set_status("配置已保存；如服务正在运行，请“停止”后重新“启动”")
        return True

    def _refresh_derived(self) -> None:
        if hasattr(self, "backend_var"):
            self.backend_var.set(backend_url(self.values))

    # ---------------- UI ----------------
    def _build_ui(self) -> None:
        frame = ttk.Frame(self.window, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="噪声信息工具箱",
                  font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Label(frame, text="便携式启动器 · 配置保存到 .env · 页面在浏览器中打开"
                  ).pack(anchor="w", pady=(0, 8))

        notebook = ttk.Notebook(frame)
        notebook.pack(fill=tk.BOTH, expand=True)
        for group in GROUPS:
            page = ttk.Frame(notebook, padding=10)
            notebook.add(page, text=group)
            self._build_group(page, group)

        actions = ttk.Frame(frame)
        actions.pack(fill=tk.X, pady=(10, 4))
        ttk.Button(actions, text="保存配置",
                   command=self.save_config).pack(side=tk.LEFT)
        ttk.Button(actions, text="启动", command=self.start).pack(side=tk.LEFT,
                                                              padx=6)
        ttk.Button(actions, text="停止", command=self.stop).pack(side=tk.LEFT)
        ttk.Button(actions, text="打开页面",
                   command=self.open_page).pack(side=tk.LEFT, padx=6)
        ttk.Button(actions, text="查看日志",
                   command=self.show_logs).pack(side=tk.LEFT)
        ttk.Button(actions, text="恢复默认值",
                   command=self.reset_defaults).pack(side=tk.RIGHT)

        self.status_var = tk.StringVar(value="未启动")
        ttk.Label(frame, textvariable=self.status_var,
                  foreground="#1f6f43").pack(anchor="w", pady=(6, 2))
        ttk.Label(
            frame,
            text=("API Key 全部留空 = 本机无认证调试模式；现场部署请设置随机 Key。"
                  "修改配置后需要“停止 → 启动”才生效。"),
            wraplength=900, foreground="#666666").pack(anchor="w")

    def _build_group(self, page: ttk.Frame, group: str) -> None:
        page.columnconfigure(1, weight=1)
        row = 0
        for field in FIELDS:
            if field["group"] != group:
                continue
            key = field["key"]
            label = ttk.Label(page, text=field["label"])
            label.grid(row=row, column=0, sticky="w", pady=4)
            self._build_widget(page, field, row)
            hint = field.get("hint")
            if hint:
                ttk.Label(page, text=hint, foreground="#888888").grid(
                    row=row, column=3, sticky="w", padx=(8, 0))
            row += 1
        if group == "基本":
            ttk.Separator(page, orient="horizontal").grid(
                row=row, column=0, columnspan=4, sticky="ew", pady=(10, 6))
            row += 1
            ttk.Label(page, text="后端地址（自动生成）").grid(
                row=row, column=0, sticky="w")
            self.backend_var = tk.StringVar(value=backend_url(self.values))
            ttk.Entry(page, textvariable=self.backend_var,
                      state="readonly").grid(row=row, column=1, sticky="ew",
                                             padx=6)
            ttk.Label(page, text="由监听地址和后端端口推导",
                      foreground="#888888").grid(row=row, column=3,
                                                 sticky="w", padx=(8, 0))
        if group == "安全与网络":
            ttk.Label(page,
                      text="目录白名单与 CORS 使用 JSON 数组，例如 "
                           '["D:/NoiseData"]',
                      foreground="#888888", wraplength=560).grid(
                row=row, column=0, columnspan=4, sticky="w", pady=(8, 0))

    def _build_widget(self, page: ttk.Frame, field: dict, row: int) -> None:
        key = field["key"]
        value = self.values.get(key, "")
        kind = field["kind"]
        if kind == "bool":
            var = tk.BooleanVar(value=bool(value))
            ttk.Checkbutton(page, variable=var).grid(row=row, column=1,
                                                     sticky="w", padx=6)
        elif kind == "choice":
            var = tk.StringVar(value=str(value))
            ttk.Combobox(page, textvariable=var, values=field["choices"],
                         state="readonly", width=16).grid(
                row=row, column=1, sticky="w", padx=6)
        elif kind == "json":
            var = tk.StringVar(value=json.dumps(value, ensure_ascii=False)
                               if isinstance(value, list) else str(value))
            ttk.Entry(page, textvariable=var).grid(row=row, column=1,
                                                   sticky="ew", padx=6)
        else:
            var = tk.StringVar(value=str(value))
            entry = ttk.Entry(page, textvariable=var,
                              show="*" if kind == "password" else "")
            entry.grid(row=row, column=1, sticky="ew", padx=6)
            if field.get("browse"):
                ttk.Button(page, text="浏览…", width=8,
                           command=lambda k=key, f=field: self._browse(k, f)
                           ).grid(row=row, column=2)
        self.vars[key] = var
        if key == "ui_port":
            var.trace_add("write", self._sync_cors)

    def _browse(self, key: str, field: dict) -> None:
        current = str(self.vars[key].get() or "")
        if field.get("browse") == "save":
            selected = filedialog.asksaveasfilename(
                title="选择数据库文件", defaultextension=".db",
                initialdir=str(Path(current).parent) if current else str(self.root),
                initialfile=Path(current).name if current else "noise_info.db")
        else:
            selected = filedialog.askdirectory(
                title=field["label"],
                initialdir=current if Path(current).is_dir() else str(self.root))
        if selected:
            self.vars[key].set(str(Path(selected).as_posix()))

    def _sync_cors(self, *_args) -> None:
        """Keep the default CORS origins in step with the UI port."""
        cors = self.vars.get("cors_origins")
        port = self.vars.get("ui_port")
        if cors is None or port is None:
            return
        try:
            new_port = int(port.get())
        except ValueError:
            return
        old_port = getattr(self, "_last_ui_port", new_port)
        try:
            current = json.loads(cors.get() or "[]")
        except ValueError:
            current = None
        if current == [f"http://127.0.0.1:{old_port}",
                       f"http://localhost:{old_port}"]:
            cors.set(json.dumps([f"http://127.0.0.1:{new_port}",
                                 f"http://localhost:{new_port}"],
                                ensure_ascii=False))
        self._last_ui_port = new_port

    def reset_defaults(self) -> None:
        if not messagebox.askyesno(APP_NAME, "恢复所有配置项为默认值？"):
            return
        self.values = sample_values(self.root)
        for field in FIELDS:
            key = field["key"]
            value = self.values.get(key, "")
            if field["kind"] == "json" and isinstance(value, list):
                self.vars[key].set(json.dumps(value, ensure_ascii=False))
            else:
                self.vars[key].set(value)
        self._refresh_derived()
        self._set_status("已恢复默认值，点击“保存配置”写入 .env")

    def _set_status(self, text: str) -> None:
        if hasattr(self, "status_var"):
            self.status_var.set(text)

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
        if not self.save_config(quiet=True):
            return
        api = int(self.values["api_port"])
        ui = int(self.values["ui_port"])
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
        api = int(self.values["api_port"])
        ui = int(self.values["ui_port"])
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
                        if self.values.get("start_browser", True):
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
        self._set_status("已停止")

    def open_page(self) -> None:
        webbrowser.open(f"http://127.0.0.1:{int(self.values.get('ui_port') or DEFAULT_UI_PORT)}")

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

# -*- coding: utf-8 -*-
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.app import create_app
from app.config import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        watch_dir=tmp_path / "audio", db_path=tmp_path / "db" / "noise.db",
        log_dir=tmp_path / "log", event_dir=tmp_path / "events",
        temp_dir=tmp_path / "temp", trash_dir=tmp_path / "trash",
    )


def _wait_export(client) -> dict:
    job = client.get("/api/v1/export/status").json()["job"]
    deadline = time.monotonic() + 10
    while job.get("state") == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get("/api/v1/export/status").json()["job"]
    return job


def test_monitor_start_stop_and_directory_listing(tmp_path: Path) -> None:
    watch = tmp_path / "watch"
    (watch / "child").mkdir(parents=True)
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        listing = client.get("/api/v1/fs/dirs", params={"path": str(watch)})
        assert listing.status_code == 200
        assert any(item["name"] == "child" for item in listing.json()["dirs"])

        started = client.post("/api/v1/monitor/start",
                              json={"watch_directory": str(watch)})
        assert started.status_code == 200
        assert started.json()["status"] == "started"
        config = client.get("/api/v1/monitor/config").json()
        assert config["watch_directory"] == str(watch.resolve())

        missing = client.post(
            "/api/v1/monitor/start",
            json={"watch_directory": str(tmp_path / "missing")})
        assert missing.status_code == 400

        stopped = client.post("/api/v1/monitor/stop")
        assert stopped.status_code == 200
        assert stopped.json()["status"] == "stopped"
        assert stopped.json()["export_job"] is not None
        assert _wait_export(client)["state"] == "done"


def test_monitor_watch_directory_persists_across_restart(tmp_path: Path) -> None:
    watch = tmp_path / "watch"
    watch.mkdir()
    with TestClient(create_app(_settings(tmp_path))) as client:
        started = client.post("/api/v1/monitor/start",
                              json={"watch_directory": str(watch)})
        assert started.status_code == 200
        assert client.get("/api/v1/monitor/config").json()[
            "watch_directory"] == str(watch.resolve())

    with TestClient(create_app(_settings(tmp_path))) as client:
        config = client.get("/api/v1/monitor/config").json()
        assert config["watch_directory"] == str(watch.resolve())

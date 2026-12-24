"""Field application version, shared by the API and file processing."""
from pathlib import Path
import tomllib

with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as _project:
    __version__ = tomllib.load(_project)["project"]["version"]

"""Print the validated release version. No network or Git changes."""
from pathlib import Path
import re

import tomllib

root = Path(__file__).resolve().parents[1]
project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
version = project["version"]
packages = tomllib.loads((root / "uv.lock").read_text("utf-8"))["package"]
if [p["version"] for p in packages if p["name"] == project["name"]] != [version]:
    raise SystemExit("uv.lock version differs from pyproject.toml")

if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
    raise SystemExit("Expected a stable X.Y.Z version")
if (root / "RELEASE_NOTES.md").read_text("utf-8").splitlines()[0] != "# v" + version:
    raise SystemExit("Release notes do not match the project version")
print(version)

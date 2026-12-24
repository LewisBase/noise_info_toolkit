"""Local only. Check sibling repositories before matching their stable tags."""
import argparse
from pathlib import Path
import subprocess
import sys

here = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--cpp", type=Path, default=here.parent / "noise_info_toolkit_gcc")
parser.add_argument("--ready", action="store_true",
                    help="also require clean Git checkouts without the local release tag")
args = parser.parse_args()
versions = []
for repo in (here, args.cpp.resolve()):
    version = subprocess.check_output(
        [sys.executable, "tools/release_version.py"], cwd=repo, text=True).strip()
    versions.append(version)
    print(f"{repo.name}  v{version}")
    if args.ready:
        def git(*cmd):
            return subprocess.check_output(["git", *cmd], cwd=repo, text=True).strip()
        if git("status", "--porcelain"):
            raise SystemExit(f"{repo.name} has uncommitted changes")
        if git("tag", "--list", f"v{version}"):
            raise SystemExit(f"{repo.name} already has tag v{version}")
        print(git("rev-parse", "HEAD"))
if len(set(versions)) != 1:
    raise SystemExit("Version mismatch")
print(f"Matching candidate v{versions[0]}. No tags or releases created.")

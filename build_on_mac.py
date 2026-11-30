"""Entry point in the source-only transfer ZIP, run with Python 3.12+ on macOS."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile


def run(*args, **kw):
    return subprocess.run(list(map(str, args)), check=True, **kw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the public Metal 3 host")
    args = parser.parse_args()
    if platform.system() != "Darwin" or sys.version_info < (3, 12):
        parser.error("Use Python 3.12+ on macOS with Xcode and the iPhoneOS SDK.")
    if args.output.exists():
        parser.error("Choose a new output directory.")
    if not shutil.which("xcodegen"):
        parser.error("XcodeGen is required (Homebrew formula: xcodegen).")
    run("xcrun", "--sdk", "iphoneos", "--show-sdk-version")
    run("xcrun", "--sdk", "iphoneos", "metal", "--version")
    here = Path(__file__).resolve().parent
    receipt = json.loads((here / "kit.json").read_text(encoding="utf-8"))
    for name, expected in receipt["files"].items():
        if hashlib.sha256((here / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Transfer file differs: {name}")
    with tempfile.TemporaryDirectory(prefix="three-houses-public-") as tmp:
        repo = Path(tmp) / "source"
        run("git", "init", "-q", repo)
        run("git", "-C", repo, "fetch", "-q", "--depth=1", receipt["repository"], receipt["base_commit"])
        run("git", "-C", repo, "checkout", "-q", "--detach", "FETCH_HEAD")
        run(sys.executable, here / "build_template.py", "--source", repo,
            "--patch", here / "metal3.patch", "--output", args.output.resolve())


if __name__ == "__main__":
    main()

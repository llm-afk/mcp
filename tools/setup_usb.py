"""Install USB services or the complete Windows x64 MCP suite."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv/Scripts/python.exe"
WHEELS = {
    "canable_sdk-0.3.0-py3-none-win_amd64.whl": "c14d9232bba6b36b2242392f50fc8887a8e019d43ab5536f6047e3686968d329",
    "drk10020_sdk-0.3.0-py3-none-any.whl": "e387e724d5eb534f39227645492f8f35173d351faaf6382dac84b25a333b4174",
}


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def register():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    home.mkdir(exist_ok=True, parents=True)
    path = home / "config.toml"
    raw = path.read_bytes() if path.exists() else b""
    servers = tomllib.loads(raw.decode("utf-8-sig")).get("mcp_servers", {})
    extra = ""
    for name in ("canable", "drk10020"):
        cwd = ROOT / (name + "-mcp")
        entry = servers.get(name)
        if entry is not None:
            if (
                Path(entry.get("command", "")) != PY
                or Path(entry.get("cwd", "")) != cwd
                or entry.get("args") != ["-B", "server.py"]
                or not entry.get("enabled", True)
            ):
                raise SystemExit(
                    f"Existing {name} configuration differs. Review {path} before retrying."
                )
            continue
        extra += (
            f"\n[mcp_servers.{name}]\ncommand = {json.dumps(str(PY), ensure_ascii=False)}\n"
            f'args = ["-B", "server.py"]\ncwd = {json.dumps(str(cwd), ensure_ascii=False)}\n'
            "enabled = true\nstartup_timeout_sec = 25\n"
        )
    if extra:
        tomllib.loads(raw.decode("utf-8-sig") + extra)
        with path.open("a+b") as out:
            out.seek(0)
            if out.read() != raw:
                raise RuntimeError("Codex configuration changed; retry")
            out.write(extra.encode("utf-8"))
    print("Codex:", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--codex", action="store_true", help="Register missing USB services"
    )
    parser.add_argument(
        "--all", action="store_true", help="Install and check all seven MCP services"
    )
    args = parser.parse_args()
    requirements = "requirements-all.txt" if args.all else "requirements-usb.txt"
    if sys.platform != "win32" or sys.maxsize < 2**32 or sys.version_info < (3, 11):
        sys.exit("Use Windows x64 with Python 3.11 or 3.12")
    for name, digest in WHEELS.items():
        if (
            hashlib.sha256((ROOT / "sdk-wheels" / name).read_bytes()).hexdigest()
            != digest
        ):
            sys.exit(f"Wheel checksum mismatch: {name}")
    uv = shutil.which("uv")
    if not PY.exists():
        if uv:
            run(uv, "venv", "--python", sys.executable, ".venv")
        else:
            run(sys.executable, "-m", "venv", ".venv")
    if uv:
        run(uv, "pip", "install", "--python", PY, "-r", requirements)
        run(uv, "pip", "check", "--python", PY)
    else:
        run(PY, "-m", "ensurepip", "--upgrade")
        run(PY, "-m", "pip", "install", "-r", requirements)
        run(PY, "-m", "pip", "check")
    run(PY, "-I", "-B", "tools/check_usb.py")
    if args.all:
        run(PY, "-I", "-B", "tools/check_all.py", *(["--codex"] if args.codex else []))
    elif args.codex:
        register()

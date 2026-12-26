"""Initialize all seven real stdio servers without connecting to hardware."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
from datetime import datetime

import tomlkit
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv/Scripts/python.exe"
SERVICES = {
    "canable": (None, 3),
    "drk10020": (None, 5),
    "jlink": ("jlink_mcp", 8),
    "siglent-scope": (None, 7),
    "tek-scope": (None, 7),
    "xds110": ("xds110_mcp", 7),
    "dyno-bench": ("dyno_bench_mcp.server", 7),
}


def spec(name):
    module, _ = SERVICES[name]
    folder = ROOT if name == "dyno-bench" else ROOT / (name + "-mcp")
    args = ["-B", "-m", module] if module else ["-B", "server.py"]
    return dict(
        command=str(PY),
        args=args,
        cwd=str(folder),
        enabled=True,
        startup_timeout_sec=30,
    )


async def check(name):
    options = spec(name)
    params = StdioServerParameters(
        command=options["command"], args=options["args"], cwd=options["cwd"]
    )
    async with (
        asyncio.timeout(35),
        stdio_client(params) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        await session.send_ping()
        tools = (await session.list_tools()).tools
        if len({t.name for t in tools}) != SERVICES[name][1]:
            raise RuntimeError(f"{name}: unexpected tools: {[t.name for t in tools]}")
        print(f"{name}: OK ({len(tools)} tools)")


async def verify():
    # Limit simultaneous Python imports on smaller machines.
    names = list(SERVICES)
    for start in range(0, len(names), 3):
        await asyncio.gather(*(check(n) for n in names[start : start + 3]))


def register(home):
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    old = path.read_bytes() if path.exists() else b""
    doc = tomlkit.parse(old.decode("utf-8-sig"))
    if "mcp_servers" not in doc:
        doc["mcp_servers"] = tomlkit.table()
    servers = doc["mcp_servers"]
    changed = []
    for name in SERVICES:
        new = spec(name)
        if name not in servers:
            servers[name] = new
            changed.append(name)
            continue
        entry = servers[name]
        if not entry.get("enabled", True) or "url" in entry:
            print(name, "kept existing disabled or remote configuration")
            continue
        command = Path(entry.get("command", ""))
        if (
            name == "dyno-bench"
            and command.name.lower() == "dyno-bench-mcp.exe"
            and command.is_file()
        ):
            print(name, "kept existing standalone installation")
            continue
        if entry.get("args") not in (
            new["args"],
            new["args"][1:],
        ) or command.name.lower() not in ("python.exe", "python"):
            print(name, "kept custom launch configuration; review manually")
            continue
        # Fix moved checkouts, preserving per-instrument env, permissions and timeout.
        for key in ("command", "cwd", "args"):
            if entry.get(key) != new[key]:
                entry[key] = new[key]
                if name not in changed:
                    changed.append(name)
    if not changed:
        print("No configuration changes:", path)
        return
    data = (
        b"\xef\xbb\xbf" if old.startswith(b"\xef\xbb\xbf") else b""
    ) + tomlkit.dumps(doc).encode()
    if tomllib.loads(data.decode("utf-8-sig")) != doc.unwrap():
        raise ValueError("Invalid generated TOML")
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as tmp:
        tmp.write(data)
        temp_path = Path(tmp.name)
    try:
        if (path.read_bytes() if path.exists() else b"") != old:
            raise RuntimeError("Codex settings changed concurrently; retry")
        if old:
            backup = home / (
                "config.toml.before-mcp-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            )
            with backup.open("xb") as f:
                f.write(old)
            print("Backup:", backup)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    print("Updated", path, ", ".join(changed))


def hardware():
    from jlink_mcp.utils import find_jlink_dll
    from xds110_mcp.backend import runtime, DebugError, java_path

    dll = find_jlink_dll()
    print("J-Link:", dll or "SEGGER software required")
    try:
        base = runtime()
        java = java_path(base)
        print("XDS110:", base, java)
    except DebugError as e:
        java = None
        print("XDS110:", e)
    for name, key in (("tek-scope", "TEK_SCOPE"), ("siglent-scope", "SIGLENT")):
        path = ROOT / (name + "-mcp") / "scope.local.json"
        cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        if not all(
            os.getenv(key + "_" + k.upper()) or cfg.get(k) for k in ("host", "serial")
        ):
            print(name, "requires local host and serial for hardware access")
    return bool(dll), bool(java)


def offer_install(name, url, digest=None):
    """Only download after an explicit choice. Leave vendor agreements to the user."""
    import hashlib
    import subprocess
    import urllib.request
    import shutil
    import webbrowser

    if input(
        f"Missing {name}. Download and open official installer? [y/N] "
    ).strip().lower() not in ("y", "yes"):
        return
    directory = ROOT / ".runtime" / "installers"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / url.rsplit("/", 1)[1]
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / target.name
        with urllib.request.urlopen(url, timeout=90) as response:
            if not response.geturl().startswith("https://"):
                raise ValueError("Expected HTTPS installer download")
            with path.open("wb") as f:
                shutil.copyfileobj(response, f)
        with path.open("rb") as f:
            if f.read(2) != b"MZ":
                print("Complete the download on the vendor website:", url)
                webbrowser.open(url)
                return
            f.seek(0)
            if digest and hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError("Installer checksum mismatch")
        publisher = "Texas Instruments" if digest else "SEGGER"
        cmd = (
            "$s=Get-AuthenticodeSignature -LiteralPath $env:MCP_INSTALLER; "
            "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notlike ('*'+$env:MCP_SIGNER+'*')) {exit 1}"
        )
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", cmd],
            env={**os.environ, "MCP_INSTALLER": str(path), "MCP_SIGNER": publisher},
            check=True,
        )
        os.replace(path, target)
    print("Finish the vendor wizard, then restart Codex:", target)
    os.startfile(str(target))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--vendors", action="store_true")
    args = parser.parse_args()
    if args.vendors:
        jlink, ti = hardware()
        if not jlink:
            offer_install(
                "SEGGER J-Link",
                "https://www.segger.com/downloads/jlink/JLink_Windows_x86_64.exe",
            )
        if not ti:
            offer_install(
                "TI UniFlash 9.7.2",
                "https://dr-download.ti.com/software-development/software-programming-tool/MD-QeJBJLj8gq/9.7.2/uniflash_sl.9.7.2.5951.exe",
                "0dc03561d5e6785bb46a1a7ab14ebcbd2c8a03b531535c75328ec7c5fe5888c8",
            )
        sys.exit(0)
    asyncio.run(verify())
    hardware()
    if args.codex:
        register(Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))

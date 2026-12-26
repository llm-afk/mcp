"""Offline checks for wheel contents, SDK loading and real MCP stdio startup."""

import asyncio
import ctypes
import hashlib
import importlib
from pathlib import Path
import sys
import zipfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def check(name, tools):
    cwd = ROOT / (name + "-mcp")
    package = name + "_sdk"
    sdk = importlib.import_module(package)
    location = Path(sdk.__file__).resolve().parent
    assert location.is_relative_to(ROOT / ".venv") and sdk.__version__ == "0.3.0", (
        location
    )
    with zipfile.ZipFile(
        next((ROOT / "sdk-wheels").glob(package + "-0.3.0-*.whl"))
    ) as z:
        for key in z.namelist():
            if key.startswith(package + "/") and key.endswith((".py", ".dll")):
                file = location / Path(key).name
                assert (
                    hashlib.sha256(file.read_bytes()).digest()
                    == hashlib.sha256(z.read(key)).digest()
                ), file
    if name == "canable":
        ctypes.CDLL(str(location / "_native.dll"))
        sys.path.insert(0, str(cwd))
        import canable
        from canable_sdk.transport import encode_usb

        for fd, size in ((False, 8), (True, 64)):
            payload = bytes(range(size))
            frame = canable.Frame(
                0x123,
                payload,
                extended=False,
                fd=fd,
                brs=fd,
                remote=False,
                remote_dlc=0,
            )
            assert encode_usb(frame)[12:] == payload
    else:
        from drk10020_sdk.protocol import Settings, parse_settings

        settings = Settings(0, 24.0, 2.0, 28.0, 3.0)
        assert parse_settings(settings.to_bytes()) == settings
    params = StdioServerParameters(
        command=sys.executable, args=["-B", "server.py"], cwd=str(cwd)
    )
    async with (
        asyncio.timeout(25),
        stdio_client(params) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        await session.send_ping()
        assert {t.name for t in (await session.list_tools()).tools} == tools
    print(name, sdk.__version__, "OK:", len(tools), "tools")


async def main():
    await check("canable", {"session", "send", "receive"})
    await check("drk10020", {"inspect", "sample", "enable", "disable", "set_target"})


if __name__ == "__main__":
    asyncio.run(main())

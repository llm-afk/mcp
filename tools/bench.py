"""Real stdio clients against isolated mock devices. No probe, port or network I/O."""
from pathlib import Path
from types import SimpleNamespace
from time import perf_counter
from statistics import median
import argparse
import asyncio
import importlib.util
import json
import sys
import contextlib

ROOT = Path(__file__).resolve().parents[1]
SERVERS = {
    "canable": ("server.py", "session", {"action": "list"}),
    "drk10020": ("server.py", "inspect", {}),
    "jlink": ("jlink_mcp/server.py", "discover", {}),
    "tek-scope": ("server.py", "scope_status", {"detail": "acquisition"}),
    "xds110": ("xds110_mcp/server.py", "discover", {}),
}


def load(name, source):
    home = ROOT / (name + "-mcp")
    sys.path.insert(0, str(home))
    if name == "canable":
        sys.modules["canable"] = SimpleNamespace(list_devices=lambda: [])
    if name == "drk10020":
        sys.modules["drk10020_sdk"] = SimpleNamespace(detect=lambda: [])
    package = name + "_mcp." if name in ("jlink", "xds110") else ""
    spec = importlib.util.spec_from_file_location(package + "server", source / home.name / SERVERS[name][0])
    server = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = server
    spec.loader.exec_module(server)
    if name in ("jlink", "xds110"):
        backend = server.worker if name == "jlink" else server.debugger
        backend.invoke = lambda *args: {"success": True, "probes": []}
    if name == "tek-scope":
        from dataclasses import make_dataclass
        identity = make_dataclass("ID", ["model"])("mock")
        server.instrument = lambda: contextlib.nullcontext((None, identity))
        server.acquisition_state = lambda scope: {"running": False}
        server.HOST = "offline"
    return server


async def bench(name, source, count):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
        args=["-B", "-X", "utf8", str(Path(__file__).resolve()), "--serve", name, "--source", str(source)])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        names = {t.name for t in tools}
        size = len(json.dumps([t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools],
                              ensure_ascii=False, separators=(",", ":")).encode())
        _, action, args = SERVERS[name]
        if action not in names:
            action, args = {"canable": "list_devices", "drk10020": "detect"}[name], {}
        times = []
        for i in range(count + 5):
            start = perf_counter()
            result = await client.call_tool(action, args)
            elapsed = (perf_counter()-start)*1000
            if result.isError:
                raise RuntimeError(result.content)
            if i >= 5:
                times.append(elapsed)
        print(name, len(names), size, round(median(times),3), round(sorted(times)[(95*count-1)//100],3), flush=True)


async def main(args):
    print("service tools bytes median_ms p95_ms", flush=True)
    for name in SERVERS:
        await bench(name, args.source, args.count)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", choices=SERVERS)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--count", type=int, default=100)
    opts = parser.parse_args()
    opts.source = opts.source.resolve()
    if opts.count < 1:
        parser.error("count must be positive")
    if opts.serve:
        load(opts.serve, opts.source).mcp.run(transport="stdio")
    else:
        asyncio.run(main(opts))

"""MCP is a thin front end to the same Python API used by validation scripts."""
import argparse
from contextlib import asynccontextmanager
import json
import sys
import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from . import __version__
from .service import Debugger
from .models import SessionRequest, ReadRequest, WriteRequest, ControlRequest, InspectRequest, FirmwareRequest

debugger=Debugger()

@asynccontextmanager
async def lifespan(_):
    try:
        yield {}
    finally:
        await anyio.to_thread.run_sync(debugger.close)

Settings.model_rebuild()
mcp=FastMCP("xds110-mcp",lifespan=lifespan,log_level="WARNING")
mcp._mcp_server.version=__version__

# Serialize before taking a worker thread. Cancelled waiters never touch the probe.
_dispatch = anyio.Lock()


async def call(name,request=None):
    async with _dispatch:
        return await anyio.to_thread.run_sync(debugger.invoke,name,request)

@mcp.tool()
async def discover()->dict:
    """Check the private TI runtime and enumerate XDS110 USB probes without attaching."""
    return await call("discover")

@mcp.tool()
async def session(request:SessionRequest)->dict:
    """Open/status/close a profile-based DSS session. Live permits non-polite access. Configured follows GEL. Close removes owned breakpoints and preserves run state."""
    return await call("session",request)

@mcp.tool()
async def read(request:ReadRequest)->dict:
    """Batch memory, registers or verified OUT symbols. C28x uses 16-bit word addresses. Live reads never request halt. Registers require halt. Use summary for large buffers."""
    return await call("read",request)

@mcp.tool()
async def write(request:WriteRequest)->dict:
    """Explicit halted memory/register write with optional readback. Flash uses firmware.
    Widths and integers are checked before writing. No automatic halt, reset or retry.
    """
    return await call("write",request)

@mcp.tool()
async def control(request:ControlRequest)->dict:
    """Halt, resume, step, wait, reset, manage owned breakpoints or flash boot. Reset requires halt and stays halted. Flash boot writes and verifies RAM boot words before reset."""
    return await call("control",request)

@mcp.tool()
async def inspect(request:InspectRequest)->dict:
    """Resolve a C global/member/array address or list target hardware breakpoint types."""
    return await call("inspect",request)

@mcp.tool()
async def firmware(request:FirmwareRequest)->dict:
    """Verify OUT or BIN, create backup or program complete writable sectors with verification. Requires halt except explicit live BIN/backup. No automatic halt, reset or run."""
    return await call("firmware",request)

@mcp.resource("ti-debug://guide")
def guide()->str:
    return ("Use discover then session open with a project JSON profile. All target requests use its session_id. "
            "C28x addresses/counts are native 16-bit words, not bytes. Read CPU registers only after explicit halt. "
            "Use firmware verify_symbols before C variable reads. Use control flash_boot(run=true) only when the project "
            "configures the correct emulation boot words. Programming requires complete erase-sector images. "
            "A disconnect invalidates the session; a timeout also has unknown completion. "
            "See README.md for setup and hardware validation scope.")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--version",action="store_true")
    parser.add_argument("--doctor",action="store_true")
    args=parser.parse_args()
    if args.version:
        print(__version__)
    elif args.doctor:
        result=debugger.discover()
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if not result["runtime_ready"]:
            raise SystemExit(2)
    else:
        mcp.run(transport="stdio")

if __name__=="__main__":main()

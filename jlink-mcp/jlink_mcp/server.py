"""Eight task-oriented MCP tools; hardware backends stay private."""
from contextlib import asynccontextmanager

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings

from . import __version__
from .api_models import (SessionRequest, ReadRequest, WriteRequest, ControlRequest,
                         InspectRequest, FirmwareRequest, ChannelRequest)
from .worker import worker
from .utils import logger


@asynccontextmanager
async def lifespan(_):
    try:
        yield {}
    finally:
        await anyio.to_thread.run_sync(worker.close)


Settings.model_rebuild()
mcp = FastMCP("jlink-mcp-server", lifespan=lifespan, log_level="WARNING")
# FastMCP 1.x otherwise advertises the MCP SDK's version during initialize.
mcp._mcp_server.version = __version__


# Serialize before taking a worker thread. Cancelled waiters never touch the probe.
_dispatch = anyio.Lock()


async def call(name, request=None):
    # Cancellation must not release ownership while the worker still runs.
    async with _dispatch:
        return await anyio.to_thread.run_sync(worker.invoke, name, request)


@mcp.tool()
async def discover() -> dict:
    """Enumerate probes, SVD profiles and capabilities without connecting to a target."""
    return await call("discover")


@mcp.tool()
async def session(request: SessionRequest) -> dict:
    """Open with chip + serial or profile. Use verify_image=true for typed access and HSS. Check image match. Status supports compact=true. Close by session_id."""
    return await call("session", request)


@mcp.tool()
async def read(request: ReadRequest) -> dict:
    """Read or snapshot memory, registers, peripherals or variables. Typed reads need a matched ELF. Use hss for timed RAM sampling to CSV. Live reads are non-atomic. Peripheral reads may have side effects."""
    return await call("read", request)


@mcp.tool()
async def write(request: WriteRequest) -> dict:
    """Explicit write with optional verification. Typed RAM requires matched ELF and halt. Group scalar items with kind=variables. continue_to resumes only after verification. No automatic halt or retry."""
    return await call("write", request)


@mcp.tool()
async def control(request: ControlRequest) -> dict:
    """Halt, resume, reset, step, wait, run_until or manage owned hardware break/watchpoints. Set/remove require halt. continue_to resumes to an owned breakpoint. Reset invalidates snapshots, RTT and breakpoints."""
    return await call("control", request)


@mcp.tool()
async def inspect(request: InspectRequest) -> dict:
    """Resolve ELF symbols, variable paths, SVD or preflight. Inspect halted Cortex-M context and fault frames. No automatic halt."""
    return await call("inspect", request)


@mcp.tool()
async def firmware(request: FirmwareRequest) -> dict:
    """Verify image without changing CPU state. Other actions require halt. Program verifies, backup never overwrites, chip erase requires confirm_chip. No auto-reset, resume or retry."""
    return await call("firmware", request)


@mcp.tool()
async def channel(request: ChannelRequest) -> dict:
    """RTT text/binary I/O, status, capture and exchange. Transfers can be partial. Check bytes_written and completion before reuse."""
    return await call("channel", request)


@mcp.resource("debug://guide")
def guide() -> str:
    """Usage guidance is a resource, not an extra hardware tool."""
    return ("Tool arguments are nested under request except for discover. Discover if the probe serial is unknown. "
            "For a known project, session(action=open, profile_path=..., serial_number=..., verify_image=true). "
            "For matched RAM scalars read(action=watch, session_id=..., items=[...]); inspect both values and errors. "
            "For an unknown name use inspect(action=find_symbol, query=...). For a struct layout use inspect(action=variable). "
            "Use read(action=hss) for running RAM scalars, channel(action=capture) for a firmware RTT stream, "
            "and control(action=wait, read_on_stop=[...]) to observe an existing stop. For repeated hits use "
            "control(action=continue_to, breakpoint_id=..., read_on_stop=[...]). A verified typed write can take "
            "the same continue_to options to check values after the firmware executes. "
            "After losing context use session(action=status, compact=true) and check meta.target and meta.session_id. "
            "Inspect full session status for image comparison details. Never replay an uncertain write.")


def main():
    logger.info("Starting J-Link MCP %s (stdio)", __version__)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

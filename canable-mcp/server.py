"""Single-adapter CANable stdio server. All payloads are raw bytes."""
from contextlib import asynccontextmanager
from threading import Lock
from importlib import import_module
from functools import partial, wraps
import anyio
from time import monotonic

from typing import Literal
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings

bus = None
lock = Lock()
_dispatch = anyio.Lock()


def device_tool(fn):
    """Keep blocking device I/O off the MCP event loop and serialize per device."""
    @wraps(fn)
    async def run(**kwargs):
        async with _dispatch:
            return await anyio.to_thread.run_sync(partial(fn, **kwargs))
    mcp.tool()(run)
    return fn


def connected():
    if bus is None:
        raise RuntimeError("Open an adapter first")
    return bus


def close():
    global bus
    with lock:
        if bus is not None:
            adapter, bus = bus, None
            adapter.close()


@asynccontextmanager
async def lifespan(server):
    try:
        yield {}
    finally:
        await anyio.to_thread.run_sync(close)



def driver():
    try:
        return import_module("canable")
    except ModuleNotFoundError as exc:
        if exc.name not in ("canable", "canable_sdk"):
            raise
        raise RuntimeError("Run py -3.12 tools/setup_usb.py in the repository root.") from exc


Settings.model_rebuild()
mcp = FastMCP("canable", lifespan=lifespan, log_level="WARNING")


def list_devices() -> dict:
    """List attached adapters without opening a bus."""
    return {"devices": [dict(serial=d.serial, product=d.product, channel=d.channel,
                             channels=d.channel_count, error=d.error)
                        for d in driver().list_devices()]}


def connect(bitrate: int, data_bitrate: int | None = None, channel: int = 0,
            serial: str | None = None, one_shot: bool = True) -> dict:
    """Open one CANable channel. Rates in bit/s. Omit data_bitrate for Classic CAN."""
    global bus
    with lock:
        if bus is not None:
            raise RuntimeError("Already connected. Disconnect before changing settings")
        if serial is None:
            devices = [d for d in driver().list_devices() if not d.error and d.channel == channel]
            if len(devices) != 1 or not devices[0].serial:
                raise ValueError("Expected one accessible adapter. Check session(list) or specify serial")
            serial = devices[0].serial
        bus = driver().open_can(serial=serial, channel=channel, bitrate=bitrate,
                               data_bitrate=data_bitrate, one_shot=one_shot)
        return dict(serial=bus.info.serial, channel=channel, bitrate=bitrate,
                    data_bitrate=data_bitrate, one_shot=one_shot)


@device_tool
def session(action: Literal["list", "open", "close"], bitrate: int | None = None,
            data_bitrate: int | None = None, channel: int = 0,
            serial: str | None = None, one_shot: bool = True) -> dict:
    """List adapters, open one channel (rates in bit/s, data_bitrate enables FD), or close."""
    if action == "open":
        if not bitrate or bitrate < 0 or channel < 0 or (data_bitrate is not None and data_bitrate <= 0):
            raise ValueError("Provide positive bit rates and a nonnegative channel")
        return connect(bitrate, data_bitrate, channel, serial, one_shot)
    if action not in ("list", "close") or (bitrate, data_bitrate, channel, serial, one_shot) != (None, None, 0, None, True):
        raise ValueError("Connection options only apply to open")
    return disconnect() if action == "close" else list_devices()


@device_tool
def send(can_id: int, data_hex: str = "", extended: bool = False, fd: bool = False,
         brs: bool = False, remote: bool = False, remote_dlc: int = 0) -> dict:
    """Submit one raw frame. Integer ID, hex bytes. Submission does not confirm delivery."""
    frame = driver().Frame(can_id, bytes.fromhex(data_hex), extended=extended,
                          fd=fd, brs=brs, remote=remote, remote_dlc=remote_dlc)
    with lock:
        connected().send(frame, echo=False)
        return {"submitted": True, "bytes": len(frame.data)}


@device_tool
def receive(count: int = 1, timeout_ms: int = 200, can_id: int | None = None,
            extended: bool | None = None) -> dict:
    """Read up to count frames within a total deadline. Nonmatching frames are consumed."""
    if not 1 <= count <= 256 or not 1 <= timeout_ms <= 5000:
        raise ValueError("count 1..256, timeout_ms 1..5000")
    if can_id is not None and not 0 <= can_id <= (0x7FF if extended is False else 0x1FFFFFFF):
        raise ValueError("CAN ID outside the requested frame format")
    frames, events = [], []
    skipped = 0
    with lock:
        adapter = connected()
        deadline = monotonic() + timeout_ms / 1000
        while len(frames) < count and len(events) < 16:
            left = deadline - monotonic()
            if left <= 0:
                break
            event = adapter.recv_event(left)
            if event is None:
                break
            f = event.frame
            if event.kind != "frame" or f is None:
                if event.kind not in ("echo", "debug", "bus_load"):
                    events.append(dict(kind=event.kind, error_id=event.error_id,
                                       data_hex=event.error_data.hex(" ")))
                continue
            if ((can_id is not None and f.arbitration_id != can_id) or
                    (extended is not None and f.extended != extended)):
                skipped += 1
                continue
            frames.append(dict(can_id=f.arbitration_id, data_hex=f.data.hex(" "),
                               fd=f.fd, brs=f.brs, extended=f.extended, esi=f.esi,
                               remote=f.remote, remote_dlc=f.remote_dlc,
                               device_us=event.device_timestamp_us, host_ns=event.host_timestamp_ns))
    return dict(frames=frames, skipped=skipped, events=events)


def disconnect() -> dict:
    """Close the channel and release the adapter."""
    close()
    return {"connected": False}


if __name__ == "__main__":
    mcp.run(transport="stdio")

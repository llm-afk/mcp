"""DRK10020 USB MCP. Leave the output unchanged on connect and disconnect."""
import os
import struct
import sys
from pathlib import Path
from threading import Lock
from importlib import import_module
from functools import partial, wraps
import anyio

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings

sdk = Path(os.environ.get("DRK10020_SDK_DIR", Path(__file__).resolve().parents[2] / "sdk"))
if (sdk / "drk10020_sdk" / "__init__.py").is_file():
    sys.path.insert(0, str(sdk))


def driver():
    try:
        return import_module("drk10020_sdk")
    except ModuleNotFoundError as exc:
        if exc.name != "drk10020_sdk":
            raise
        raise RuntimeError("Install drk10020_sdk or set DRK10020_SDK_DIR to its parent.") from exc


Settings.model_rebuild()
mcp = FastMCP("drk10020", log_level="WARNING")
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


def matches(state, voltage, current):
    # Wire format is float32. Compare against exactly what the device can store.
    if not (0 <= voltage <= 100 and 0.001 <= current <= 20):
        return False
    target = struct.unpack(">ff", struct.pack(">ff", voltage, current))
    return (state["voltage"], state["current"]) == target


def detect() -> list[dict]:
    """Query USB CH340 candidates for DRK10020 identities. No output commands."""
    with lock:
        return driver().detect()


def settings(port: str) -> dict:
    """Read panel settings and identity. Setpoints are not measured values."""
    with lock, driver().connect(port) as unit:
        return {"model": unit.info["model"], "port": port, "settings": unit.settings()}


@device_tool
def inspect(port: str | None = None) -> dict:
    """Omit port to detect USB supplies. With port, read identity and panel settings only."""
    if port is None:
        return {"devices": detect()}
    if not port.strip():
        raise ValueError("Provide a port or omit it to detect devices")
    return settings(port)


@device_tool
def disable(port: str) -> dict:
    """Switch off the output and verify the reported state."""
    with lock, driver().connect(port) as unit:
        return unit.disable()


@device_tool
def set_target(port: str, voltage_v: float, limit_a: float, allow_live: bool = False) -> dict:
    """Write voltage and current limit, preserving output state. Live changes require allow_live."""
    if not (0 <= voltage_v <= 100 and 0.001 <= limit_a <= 20):
        raise ValueError("Target outside SDK limits")
    with lock, driver().connect(port) as unit:
        before = unit.settings()
        if before["enabled"] and not allow_live:
            raise ValueError("Output on. Live target change requires explicit consent")
        unit.set_target(voltage_v, limit_a)
        after = unit.settings()
        if (after["enabled"] != before["enabled"] or
                not matches(after, voltage_v, limit_a)):
            raise RuntimeError(f"Target readback mismatch: {after}")
        sample = unit.latest
        return {"settings": after, **measurement(sample)}


def measurement(sample):
    voltage, current = sample["voltage_samples"], sample["current_samples"]
    return {"mean_v": sum(voltage) / len(voltage), "mean_a": sum(current) / len(current),
            "voltage_samples": voltage, "current_samples": current}


@device_tool
def sample(port: str, expected_v: float, expected_limit_a: float) -> dict:
    """Re-send unchanged setpoints to obtain 22 measurements. This sends a control frame."""
    with lock, driver().connect(port) as unit:
        before = unit.settings()
        if not matches(before, expected_v, expected_limit_a):
            raise ValueError("Unexpected setpoints")
        unit.set_target(before["voltage"], before["current"])
        if unit.settings() != before:
            raise RuntimeError("Panel settings changed during measurement")
        return measurement(unit.latest)


@device_tool
def enable(port: str, expected_v: float, expected_limit_a: float) -> dict:
    """Energize only if both panel setpoints match the explicitly approved values."""
    with lock, driver().connect(port) as unit:
        state = unit.settings()
        if not matches(state, expected_v, expected_limit_a):
            raise ValueError("Unexpected setpoints")
        if state["enabled"]:
            return state
        unit.set_target(expected_v, expected_limit_a)
        result = unit.enable()
        if not result["enabled"] or not matches(result, expected_v, expected_limit_a):
            raise RuntimeError("Enable readback mismatch. Inspect panel before retrying.")
        return result


if __name__ == "__main__":
    mcp.run()

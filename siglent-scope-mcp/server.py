"""SIGLENT SDS1204X HD, raw SCPI over LAN. One identity-checked session per call."""
import base64
import io
import json
import math
import os
import socket
import struct
from contextlib import contextmanager
from functools import partial, wraps
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import anyio
import numpy as np
from PIL import Image
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field, FiniteFloat

ROOT = Path(__file__).resolve().parent
OUTPUT = Path(os.getenv("SIGLENT_OUTPUT", ROOT / "captures"))
Channel = Literal["C1", "C2", "C3", "C4"]
Positive = Annotated[FiniteFloat, Field(gt=0)]
Settings.model_rebuild()
mcp = FastMCP("siglent-scope", log_level="WARNING")
_dispatch = anyio.Lock()


def tool(fn):
    @wraps(fn)
    async def run(**kwargs):
        async with _dispatch:
            return await anyio.to_thread.run_sync(partial(fn, **kwargs))
    mcp.tool()(run)
    return fn


class Scope:
    def __init__(self, sock, stream):
        self.sock, self.stream = sock, stream

    def send(self, command):
        self.sock.sendall((command + "\n").encode("ascii"))

    def read(self, n):
        data = self.stream.read(n)
        if len(data) != n:
            raise EOFError(f"Truncated SCPI response ({len(data)}/{n})")
        return data

    def first(self):
        # SDS binary replies can end in two newlines.
        for _ in range(6):
            c = self.read(1)
            if c not in (b"\n", b"\r"):
                return c
        raise ValueError("Missing SCPI payload")

    def ask(self, command):
        self.send(command)
        data = self.first() + self.stream.readline(4096)
        if not data.endswith(b"\n"):
            raise ValueError("Incomplete SCPI line")
        return data.decode("ascii").strip()

    def block(self, command, limit):
        self.send(command)
        if self.first() != b"#":
            raise ValueError("Expected IEEE 488.2 definite length block")
        digits = int(self.read(1))
        if not digits:
            raise ValueError("Indefinite block")
        size = int(self.read(digits))
        if not 0 < size <= limit:
            raise ValueError(f"Unexpected block length {size}")
        return self.read(size)

    def bmp(self):
        self.send("PRIN? BMP")
        header = self.first() + self.read(5)
        size = int.from_bytes(header[2:], "little")
        if header[:2] != b"BM" or not 54 <= size <= 16_000_000:
            raise ValueError("Invalid bitmap")
        return header + self.read(size - 6)

    def identify(self, serial):
        fields = [x.strip() for x in self.ask("*IDN?").split(",")]
        if (len(fields) != 4 or "siglent" not in fields[0].lower()
                or fields[1] != "SDS1204X HD" or fields[2] != serial):
            raise RuntimeError("Unexpected manufacturer, model or serial. No control issued.")
        self.idn = dict(zip(("vendor", "model", "serial", "firmware"), fields))


@contextmanager
def connect():
    path = ROOT / "scope.local.json"
    cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    host = os.getenv("SIGLENT_HOST") or cfg.get("host")
    serial = os.getenv("SIGLENT_SERIAL") or cfg.get("serial")
    if not host or not serial:
        raise ValueError("Set SIGLENT_HOST and SIGLENT_SERIAL or scope.local.json")
    with socket.create_connection((host, 5025), timeout=5) as sock, sock.makefile("rb") as stream:
        sock.settimeout(12)
        scope = Scope(sock, stream)
        scope.identify(serial)
        yield scope


def channel_info(s, ch):
    prefix = "CHAN" + ch[1] + ":"
    return {name: cast(s.ask(prefix + cmd + "?")) for name, cmd, cast in (
        ("display", "SWIT", str), ("scale", "SCAL", float), ("offset", "OFFS", float),
        ("coupling", "COUP", str), ("probe", "PROB", float), ("unit", "UNIT", str))}


def timing(s):
    return {"seconds_per_div": float(s.ask("TIM:SCAL?")), "delay_s": float(s.ask("TIM:DEL?")),
            "sample_rate_hz": float(s.ask("ACQ:SRAT?")), "points": int(float(s.ask("ACQ:POIN?")))}


def trigger(s):
    result = dict(state=s.ask("TRIG:STAT?"), mode=s.ask("TRIG:MODE?"), type=s.ask("TRIG:TYPE?"))
    if result["type"].upper() == "EDGE":
        result.update(source=s.ask("TRIG:EDGE:SOUR?"), slope=s.ask("TRIG:EDGE:SLOP?"),
                      level=s.ask("TRIG:EDGE:LEV?"))
    return result


@tool
def sds_status() -> dict:
    """Read identity, acquisition, trigger and all four channels without changing settings."""
    with connect() as s:
        return dict(**s.idn, **timing(s), trigger=trigger(s),
                    channels={ch: channel_info(s, ch) for ch in ("C1", "C2", "C3", "C4")})


@tool
def sds_channel(channel: Channel, display: bool | None = None, scale_per_div: Positive | None = None,
                offset: FiniteFloat | None = None, coupling: Literal["AC", "DC", "GND"] | None = None) -> dict:
    """Read or set display, vertical scale, offset and coupling. Return instrument readback."""
    with connect() as s:
        for key, value in (("SWIT", None if display is None else ("ON" if display else "OFF")),
                           ("COUP", coupling), ("SCAL", scale_per_div), ("OFFS", offset)):
            if value is not None:
                s.send(f"CHAN{channel[1]}:{key} {value}")
        return channel_info(s, channel)


@tool
def sds_timebase(seconds_per_div: Positive | None = None, delay_s: FiniteFloat | None = None) -> dict:
    """Read or set horizontal scale and delay in seconds. Returns actual settings."""
    with connect() as s:
        if seconds_per_div is not None:
            s.send(f"TIM:SCAL {seconds_per_div}")
        if delay_s is not None:
            s.send(f"TIM:DEL {delay_s}")
        return timing(s)


@tool
def sds_edge(channel: Channel, level: FiniteFloat, slope: Literal["rise", "fall", "either"]) -> dict:
    """Select edge trigger and return the actual trigger settings."""
    direction = {"rise": "RISing", "fall": "FALLing", "either": "ALTernate"}[slope]
    with connect() as s:
        for cmd in ("TRIG:TYPE EDGE", f"TRIG:EDGE:SOUR {channel}",
                    f"TRIG:EDGE:SLOP {direction}", f"TRIG:EDGE:LEV {level}"):
            s.send(cmd)
        return trigger(s)


@tool
def sds_acquire(action: Literal["status", "run", "stop", "single", "force"] = "status") -> dict:
    """Read trigger status or explicitly change acquisition. Single arms without waiting."""
    with connect() as s:
        if action != "status":
            s.send({"run": "TRIG:RUN", "stop": "TRIG:STOP", "single": "TRIG:MODE SING",
                    "force": "TRIG:MODE FTRIG"}[action])
        return trigger(s)


def save(data, ext):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / f"sds-{uuid4().hex}.{ext}"
    with path.open("xb") as out:
        out.write(data)
    return str(path.resolve())


@tool
def sds_screenshot() -> CallToolResult:
    """Return the live display and save a PNG on the PC."""
    with connect() as s:
        bmp = s.bmp()
    with Image.open(io.BytesIO(bmp)) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "PNG")
    data = buf.getvalue()
    return CallToolResult(content=[TextContent(type="text", text=save(data, "png")),
        ImageContent(type="image", mimeType="image/png", data=base64.b64encode(data).decode())])


def preamble(raw):
    if len(raw) < 332 or not raw.startswith(b"WAVEDESC"):
        raise ValueError("Invalid WAV:PRE descriptor")
    n, = struct.unpack_from("<i", raw, 116)
    scale, offset, codes = struct.unpack_from("<fff", raw, 156)
    bits, = struct.unpack_from("<h", raw, 172)
    dt, delay = struct.unpack_from("<fd", raw, 176)
    probe, = struct.unpack_from("<f", raw, 328)
    if (not all(map(math.isfinite, [scale, offset, codes, dt, delay, probe]))
            or min(n, scale, codes, dt, probe) <= 0 or not 1 <= bits <= 16):
        raise ValueError("Invalid waveform scaling")
    return n, dt, delay, bits, scale * probe / codes, offset * probe


@contextmanager
def transfer(s):
    old = {k: s.ask(f"WAV:{k}?") for k in ("SOUR", "BYT", "WIDT", "STAR", "INT", "POIN")}
    if any(not v.isalnum() for v in old.values()):
        raise ValueError("Unsupported waveform settings")
    try:
        for setting in ("POIN 0", "STAR 0", "INT 1", "BYT LSB"):
            s.send("WAV:" + setting)
        yield
    finally:
        s.send("WAV:POIN 0")
        for k, v in old.items():
            s.send(f"WAV:{k} {v}")
        for k, v in old.items():
            if s.ask(f"WAV:{k}?") != v:
                raise RuntimeError(f"Check WAV:{k}, transfer setting not restored")


@tool
def sds_capture(channel: Channel = "C1", start: Annotated[int, Field(ge=0)] = 0,
                points: Annotated[int, Field(ge=1, le=1000000)] | None = None) -> dict:
    """Export one displayed analog channel to CSV with stats. Normal YT, zero-based start,
    max 1M samples. No pause. Stop explicitly before comparing channels from the same frame."""
    with connect() as s:
        info = channel_info(s, channel)
        if info["display"] != "ON":
            raise ValueError(f"{channel} is off")
        state = s.ask("TRIG:STAT?")
        with transfer(s):
            s.send("WAV:SOUR " + channel)
            if s.ask("WAV:SOUR?") != channel:
                raise ValueError("Source selection failed")
            n, dt, delay, bits, gain, offset = preamble(s.block("WAV:PRE?", 65536))
            count = min(n-start, 1000000) if points is None else points
            if count <= 0 or start + count > n:
                raise ValueError(f"Select a window inside {n} samples")
            width = "WORD" if bits > 8 else "BYTE"
            s.send("WAV:WIDT " + width)
            s.send(f"WAV:STAR {start}")
            s.send(f"WAV:POIN {count}")
            if (s.ask("WAV:WIDT?") != width or int(s.ask("WAV:STAR?")) != start
                    or int(s.ask("WAV:INT?")) != 1 or s.ask("WAV:BYT?") != "LSB"):
                raise RuntimeError("Unexpected transfer format")
            data = s.block("WAV:DATA?", count * 2)
    raw = np.frombuffer(data, dtype="<i2" if bits > 8 else "i1")
    if len(raw) != count:
        raise ValueError(f"Requested {count}, got {len(raw)} samples")
    values = raw.astype(float) * gain - offset
    times = (np.arange(count) + start - n / 2) * dt + delay
    buf = io.BytesIO()
    np.savetxt(buf, np.column_stack((times, values)), delimiter=",", fmt="%.12g",
               header=f"time_s,{channel}_{info['unit']}", comments="")
    return dict(path=save(buf.getvalue(), "csv"), channel=channel, unit=info["unit"],
                record_points=n, start=start, points=count, dt_s=dt, first_s=float(times[0]),
                last_s=float(times[-1]), trigger_state=state, minimum=float(values.min()),
                maximum=float(values.max()), mean=float(values.mean()), peak_to_peak=float(np.ptp(values)),
                rms=float(np.sqrt(np.mean(values**2))))


if __name__ == "__main__":
    mcp.run(transport="stdio")

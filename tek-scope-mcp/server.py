"""Local stdio MCP for the bench Tektronix MSO44B."""
import anyio
import base64
import csv
import io
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from functools import partial, wraps
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
if (ROOT / "visa_deps").is_dir():
    sys.path.insert(0, str(ROOT / "visa_deps"))
import numpy as np
from PIL import Image
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field, FiniteFloat
from tek_sdk import Scope
from tek_sdk.waveform import WfmPreamble, build_waveform

Settings.model_rebuild()
mcp = FastMCP("tek-scope", log_level="WARNING")
mcp._mcp_server.version = "0.3.0"
# Serialize instrument requests before dispatch so a cancelled waiter never
# operates the scope later. Leave the MCP loop free to serve discovery and ping.
_dispatch = anyio.Lock()


def instrument_tool(fn):
    @wraps(fn)
    async def run(**kwargs):
        async with _dispatch:
            return await anyio.to_thread.run_sync(partial(fn, **kwargs))
    mcp.tool()(run)
    return fn


def check_wait_cancelled():
    # Allow regular synchronous SDK callers outside an AnyIO worker.
    try:
        anyio.from_thread.check_cancelled()
    except RuntimeError:
        pass


config_path = ROOT / "scope.local.json"
local = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
HOST = os.environ.get("TEK_SCOPE_HOST") or local.get("host")
SERIAL = os.environ.get("TEK_SCOPE_SERIAL") or local.get("serial")
OUTPUT = Path(os.environ.get("TEK_SCOPE_OUTPUT", ROOT / "captures")).resolve()
lock = Lock()
Channel = Literal["CH1", "CH2", "CH3", "CH4"]
Positive = Annotated[FiniteFloat, Field(gt=0)]


@contextmanager
def instrument():
    if not HOST or not SERIAL:
        raise ValueError("Set host and serial in scope.local.json or TEK_SCOPE_HOST and TEK_SCOPE_SERIAL")
    with lock, Scope.open(HOST, transport="visa", timeout=8) as scope:
        ident = scope.idn
        if (ident.manufacturer.upper(), ident.model.upper(), ident.serial) != ("TEKTRONIX", "MSO44B", SERIAL):
            raise ValueError(f"Unexpected instrument at {HOST}: {ident}")
        session = scope.session
        header = session.query("HEADer?").split()[-1].upper()
        if header not in ("0", "1", "OFF", "ON"):
            raise ValueError(f"Unexpected HEADER reply: {header}")
        restore = header in ("1", "ON")
        if restore:
            session.write("HEADer OFF")
        try:
            yield scope, ident
        finally:
            if restore:
                session.write("HEADer ON")


def capture_path(suffix):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    return OUTPUT / f"{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:10]}{suffix}"


def acquisition_state(scope):
    return {"running": scope.acquire.state, "stop_after": scope.acquire.stop_after,
            "trigger_state": scope.session.query("TRIGger:STATE?"), "acquisitions": scope.acquisitions()}


def available_sources(scope):
    reply = scope.session.query("DATa:SOUrce:AVAILable?")
    sources = [s.strip().strip('"').upper() for s in reply.split(",")]
    return [s for s in sources if s and s != "NONE"]


def require_waveforms(scope, channels, wait_s=0):
    deadline = time.monotonic() + wait_s
    while True:
        sources = available_sources(scope)
        missing = [channel for channel in channels if channel not in sources]
        if not missing:
            return
        if time.monotonic() >= deadline:
            raise ValueError(f"No waveform for {missing} in this record; available: {sources}. Acquire with all requested channels enabled.")
        time.sleep(.1)


@instrument_tool
def scope_status(detail: Literal["full", "acquisition"] = "full") -> dict:
    """full 读取身份、选件、触发、时基、通道。轮询采集进度用 acquisition，只读身份与采集状态。"""
    with instrument() as (scope, ident):
        if detail == "acquisition":
            return {"host": HOST, **asdict(ident), **acquisition_state(scope)}
        trig = scope.trigger
        trigger = {"type": trig.type, "mode": trig.mode}
        if trigger["type"].upper() == "EDGE":
            trigger.update(source=trig.source, slope=trig.slope)
            if trigger["source"].upper() in ("CH1", "CH2", "CH3", "CH4"):
                trigger["level"] = trig.level
        channels = {}
        for i in range(1, 5):
            ch = scope.ch(i)
            channels[f"CH{i}"] = {"display": ch.display, "scale_per_div": ch.scale, "coupling": ch.coupling}
        return {"host": HOST, **asdict(ident), "options": scope.options, **acquisition_state(scope),
                "trigger": trigger, "seconds_per_div": scope.horizontal.scale,
                "sample_rate_hz": scope.horizontal.sample_rate, "record_length": scope.horizontal.record_length,
                "channels": channels, "available_sources": available_sources(scope)}


@instrument_tool
def scope_edge(channel: Channel, level: FiniteFloat, slope: Literal["rise", "fall"],
               mode: Literal["normal", "auto"] = "normal") -> dict:
    """设置 A 边沿触发并回读。level 使用通道的探头单位。normal 适合等待真实边沿。"""
    with instrument() as (scope, _):
        trig = scope.trigger
        trig.type = "EDGE"
        trig.source = channel
        trig.slope = slope.upper()
        trig.mode = mode.upper()
        trig.level = level
        actual = {"type": trig.type, "source": trig.source, "slope": trig.slope, "mode": trig.mode,
                  "level": trig.level}
        if not (actual["type"] == "EDGE" and actual["source"] == channel and
                actual["slope"].startswith(slope.upper()) and actual["mode"].startswith(mode[:3].upper())):
            raise RuntimeError(f"Trigger readback mismatch: {actual}")
        return actual


def wait_single(scope, timeout_s):
    if scope.acquire.stop_after.upper() != "SEQUENCE":
        raise ValueError("Use single before wait. The instrument is in continuous mode.")
    deadline = time.monotonic() + timeout_s
    while scope.acquire.state and time.monotonic() < deadline:
        check_wait_cancelled()
        time.sleep(min(.15, max(0, deadline - time.monotonic())))
    check_wait_cancelled()
    state = acquisition_state(scope)
    if state["stop_after"].upper() != "SEQUENCE":
        raise RuntimeError("Acquisition mode changed during wait")
    outcome = "still_armed" if state["running"] else (
        "record_available" if state["acquisitions"] else "stopped_without_record")
    return {"outcome": outcome, **state}


@instrument_tool
def scope_acquire(action: Literal["single", "run", "stop", "wait", "force"],
                  timeout_s: Annotated[FiniteFloat, Field(ge=0, le=15)] = 3) -> dict:
    """single 武装后立即返回，wait 等待 0–15 秒，超时保持武装。force 仅在明确要求强制触发时使用，适合台架自检。run 连续运行，stop 停止。"""
    with instrument() as (scope, _):
        if action == "wait":
            return {"requested": action, **wait_single(scope, timeout_s)}
        if action == "force":
            if scope.acquire.stop_after.upper() != "SEQUENCE" or not scope.acquire.state:
                raise ValueError("Force requires an armed single acquisition")
            scope.session.write("TRIGger FORCe")
        elif action == "stop":
            scope.stop()
        else:
            scope.acquire.stop_after = "SEQuence" if action == "single" else "RUNSTop"
            scope.run()
        return {"requested": action, **acquisition_state(scope)}


def screen_bytes(scope):
    png = scope.screenshot(remote_path=f"C:/mcp_{uuid4().hex}.png")
    with Image.open(io.BytesIO(png)) as img:
        if img.format != "PNG":
            raise ValueError("Instrument did not return a PNG")
        img.verify()
    return png


@instrument_tool
def scope_screenshot() -> CallToolResult:
    """读取屏幕 PNG，保存到电脑并将图片返回给客户端。"""
    with instrument() as (scope, _):
        png = screen_bytes(scope)
    path = capture_path(".png")
    with path.open("xb") as out:
        out.write(png)
    return CallToolResult(content=[TextContent(type="text", text=str(path)),
                                   ImageContent(type="image", mimeType="image/png",
                                                data=base64.b64encode(png).decode("ascii"))])


def window_size(length, start, points):
    n = length - start + 1 if points is None else points
    if not (start >= 1 and 1 <= n <= 1000000 and start + n - 1 <= length):
        raise ValueError(f"Record length {length}; select 1..1000000 points inside the record")
    return n


@contextmanager
def transfer_settings(s):
    """Save the shared DATA subsystem once, including on failed channel reads."""
    keys = ["SOUrce", "ENCdg", "WIDth", "STARt", "STOP"]
    source, enc, width, first, last = [s.query(f"DATa:{k}?") for k in keys]
    try:
        yield
    finally:
        s.write("DATa:STARt 1")
        for k, v in zip(["SOUrce","ENCdg","WIDth","STOP","STARt"], [source,enc,width,last,first]):
            s.write(f"DATa:{k} {v}")


def read_selected(s, channel, start, n):
    # A source change can affect scaling or range. Reapply these per channel.
    for k, v in (("SOUrce", channel), ("ENCdg", "RIBinary"), ("WIDth", 2),
                 ("STARt", 1), ("STOP", start+n-1), ("STARt", start)):
        s.write(f"DATa:{k} {v}")

    def pre(key):
        try:
            return s.query(f"WFMOutpre:{key}?").strip('"')
        except Exception as exc:
            raise RuntimeError(f"{channel}: waveform {key} unavailable: {exc}") from exc

    if pre("PT_Fmt").upper() != "Y":
        raise ValueError("Only scalar analog Y samples are supported")
    p = WfmPreamble(byte_nr=int(pre("BYT_Nr")), bn_fmt=pre("BN_Fmt"), byte_order=pre("BYT_Or"),
                    nr_pt=int(pre("NR_Pt")), x_zero=float(pre("XZEro")), x_incr=float(pre("XINcr")),
                    pt_off=float(pre("PT_Off")), x_unit=pre("XUNit"), y_mult=float(pre("YMUlt")),
                    y_off=float(pre("YOFf")), y_zero=float(pre("YZEro")))
    raw = s.query_raw("CURVe?")
    if p.byte_nr != 2 or p.bn_fmt.upper() != "RI" or len(raw) != n*p.byte_nr:
        raise ValueError(f"Unexpected transfer: {len(raw)} bytes for {n} requested samples")
    wave = build_waveform(channel, raw, p)
    wave.y_unit = pre("YUNit")
    return wave


def read_channel(scope, channel, start, points):
    if not scope.ch(int(channel[-1])).display:
        raise ValueError(f"{channel} is not displayed; enable the channel before reading")
    length = scope.horizontal.record_length
    n = window_size(length, start, points)
    with transfer_settings(scope.session):
        return read_selected(scope.session, channel, start, n), length


def save_csv(path, columns, headers):
    if not columns or len(columns) != len(headers) or len({len(col) for col in columns}) != 1:
        raise ValueError("CSV columns must match the header and have equal lengths")
    temp = path.with_suffix(".part")
    try:
        with temp.open("x", encoding="utf-8", newline="") as out:
            csv.writer(out, lineterminator="\n").writerow(headers)
            # Preserve %.17g round trips without a full interleaved matrix or a write per row.
            fmt = ",".join(["%.17g"] * len(columns)) + "\n"
            for i in range(0, len(columns[0]), 4096):
                chunk = [col[i:i+4096] for col in columns]
                out.write("".join(fmt % row for row in zip(*chunk)))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def scope_waveform(channel: Channel, start: Annotated[int, Field(ge=1)] = 1,
                   points: Annotated[int, Field(ge=1, le=1000000)] | None = None) -> dict:
    """将一个模拟通道导出为带单位的 CSV，返回路径和统计。start 从 1 开始，默认读到末尾，单次最多 100 万点。多次读取要对齐到同一记录时先停止采集。"""
    with instrument() as (scope, _):
        wave, length = read_channel(scope, channel, start, points)
    path = capture_path(f"_{channel}.csv")
    save_csv(path, [wave.t, wave.y], [f"time_{wave.x_unit}", f"{channel}_{wave.y_unit}"])
    return {"file": str(path), "channel": channel, "points": len(wave.y), "start": start, "record_length": length,
            "time_unit": wave.x_unit, "amplitude_unit": wave.y_unit, "dt": wave.x_incr,
            "first_time": float(wave.t[0]), "last_time": float(wave.t[-1]),
            "min": float(wave.y.min()), "max": float(wave.y.max()), "mean": float(wave.y.mean())}


@instrument_tool
def scope_channel(channel: Channel, display: bool | None = None, scale_per_div: Positive | None = None,
                  offset: FiniteFloat | None = None) -> dict:
    """读取或调整一个通道的显示、每格幅值及垂直偏置。幅值和偏置使用探头单位，仅写指定字段。"""
    with instrument() as (scope, _):
        ch = scope.ch(int(channel[-1]))
        edits = {"display": display, "scale": scale_per_div, "offset": offset}
        before = {key: getattr(ch, key) for key in edits}
        if all(v is None or before[k] == v for k, v in edits.items()):
            return {"channel": channel, "display": before["display"], "scale_per_div": before["scale"],
                    "offset": before["offset"]}
        changed = []
        try:
            for key, value in edits.items():
                if value is not None and value != before[key]:
                    changed.append(key)
                    setattr(ch, key, value)
            result = {"channel": channel, "display": ch.display, "scale_per_div": ch.scale, "offset": ch.offset}
            if display is not None and result["display"] != display:
                raise RuntimeError(f"Channel display readback mismatch: {result}")
            return result
        except Exception:
            # Scale can affect the permitted offset: restore scale before the original offset.
            if "scale" in changed:
                ch.scale = before["scale"]
            if "offset" in changed or "scale" in changed:
                ch.offset = before["offset"]
            if "display" in changed:
                ch.display = before["display"]
            raise


@instrument_tool
def scope_timebase(seconds_per_div: Positive | None = None,
                   pretrigger_percent: Annotated[FiniteFloat, Field(ge=0, le=100)] | None = None) -> dict:
    """读取或设置每格秒数、触发前占屏百分比，返回实际时基、触发位置、记录长度和采样率。延迟模式下仅允许调整时基。"""
    with instrument() as (scope, _):
        horizontal = scope.horizontal
        delayed = scope.session.query_bool("HORizontal:DELay:MODe?")
        if pretrigger_percent is not None and delayed:
            raise ValueError("Horizontal delay is on; turn it off before setting the pretrigger percentage")
        if seconds_per_div is not None:
            horizontal.scale = seconds_per_div
        if pretrigger_percent is not None:
            horizontal.position = pretrigger_percent
        return {"seconds_per_div": horizontal.scale, "sample_rate_hz": horizontal.sample_rate,
                "record_length": horizontal.record_length, "delay_mode": delayed,
                "pretrigger_percent": horizontal.position}


@contextmanager
def frozen_record(scope, *, single_only=False):
    running = scope.acquire.state
    if single_only and (running or scope.acquire.stop_after.upper() != "SEQUENCE"):
        raise RuntimeError("Single acquisition changed before export")
    if running and scope.acquire.stop_after.upper() != "RUNSTOP":
        raise ValueError("Single sequence is armed; wait for the trigger or explicitly stop it first")
    if not scope.acquisitions():
        raise ValueError("No completed acquisition yet; wait for a trigger before exporting")
    try:
        if running:
            scope.stop()
            scope.session.opc(timeout=5)
            scope.wait(timeout=5)
        count = scope.acquisitions()
        if not count:
            raise RuntimeError("No completed record after stop")
        yield running
        now_running = scope.acquire.state
        after = scope.acquisitions()
        if now_running or after != count or (single_only and scope.acquire.stop_after.upper() != "SEQUENCE"):
            raise RuntimeError(f"Acquisition changed during export (running={now_running}, count={count}->{after}); discarded the capture")
    finally:
        if running:
            scope.run()


def wave_stats(w):
    y = w.y
    imin, imax = y.argmin(), y.argmax()
    low, high = float(y[imin]), float(y[imax])
    return {"unit": w.y_unit, "time_unit": w.x_unit, "first_time": float(w.t[0]),
            "last_time": float(w.t[-1]), "dt": w.x_incr, "min": low, "max": high,
            "peak_to_peak": high-low, "mean": float(y.mean()),
            "rms": float(np.sqrt(np.einsum("i,i->", y, y) / len(y))),
            "min_time": float(w.t[imin]), "max_time": float(w.t[imax])}


def save_npz(path, waves, result):
    arrays = {f"{ch}_{key}": arr for ch, wave in waves.items()
              for key, arr in (("time", wave.t), ("value", wave.y))}
    temp = path.with_suffix(".part")
    try:
        with temp.open("xb") as out:
            np.savez(out, metadata=json.dumps(result, ensure_ascii=False), **arrays)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@instrument_tool
def scope_capture(channels: Annotated[list[Channel], Field(min_length=1, max_length=4)],
                  start: Annotated[int, Field(ge=1)] = 1,
                  points: Annotated[int, Field(ge=1, le=1000000)] | None = None,
                  output: Literal["csv", "summary", "npz"] = "csv",
                  wait_single_s: Annotated[FiniteFloat, Field(ge=0, le=15)] | None = None,
                  screenshot: bool = False) -> dict:
    """同一帧读取 1–4 路，返回极值与时刻、均值、峰峰值和 RMS。csv 默认导出，summary 仅统计，npz 快速存数组。screenshot 同帧存 PNG。连续运行会暂停后恢复。wait_single_s 仅等待已武装的单次采集，超时返回 still_armed，不强制触发。"""
    if not 1 <= len(channels) <= 4 or len(set(channels)) != len(channels):
        raise ValueError("Select 1–4 distinct channels")
    waves, stats = {}, {}
    with instrument() as (scope, ident):
        if wait_single_s is not None:
            state = wait_single(scope, wait_single_s)
            if state["outcome"] != "record_available":
                return {"file": None, **state}
        length = scope.horizontal.record_length
        n = window_size(length, start, points)
        for channel in channels:
            if not scope.ch(int(channel[-1])).display:
                raise ValueError(f"Enable {channel} before capture")
        if scope.acquire.state and scope.acquire.stop_after.upper() == "RUNSTOP":
            require_waveforms(scope, channels, wait_s=1)
        with frozen_record(scope, single_only=wait_single_s is not None) as resumed:
            require_waveforms(scope, channels)
            with transfer_settings(scope.session):
                for channel in channels:
                    wave = read_selected(scope.session, channel, start, n)
                    if output == "summary":
                        stats[channel] = wave_stats(wave)
                    else:
                        # Only retain the calibrated axes, not a third copy of the samples.
                        wave.raw = np.empty(0)
                        waves[channel] = wave
                    del wave
            png = screen_bytes(scope) if screenshot else None
    # File work runs after the acquisition and the instrument lock have been released.
    stats.update({ch: wave_stats(w) for ch, w in waves.items()})
    result = {"file": None, "output": output, "outcome": "captured", "start": start,
              "record_length": length, "points_per_channel": n, "continuous_resumed": resumed,
              "channels": stats, "instrument": asdict(ident)}
    if output == "summary" and png is None:
        return result
    path = capture_path("_" + "_".join(channels) + "." + output)
    if output == "csv":
        columns, headers = [], []
        for channel, wave in waves.items():
            columns.extend([wave.t, wave.y])
            headers.extend([f"{channel}_time_{wave.x_unit}", f"{channel}_{wave.y_unit}"])
        save_csv(path, columns, headers)
    elif output == "npz":
        save_npz(path, waves, result)
    if output != "summary":
        result["file"] = str(path)
    if png is not None:
        image = path.with_suffix(".png")
        with image.open("xb") as out:
            out.write(png)
        result["screenshot"] = str(image)
    return result


if __name__ == "__main__":
    mcp.run(transport="stdio")

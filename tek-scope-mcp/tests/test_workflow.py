"""Offline replay of typical MSO44B requests. No hardware, network or user files."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
import server
from tek_sdk import Scope
from tek_sdk.transport import TransportError, VisaTransport


class Replay:
    def __init__(self, n=4):
        self.calls = []
        self.n = n
        self.running = False
        self.mode = "SEQUENCE"
        self.fail = None
        self.values = dict(SOUrce="CH3", ENCdg="ASCII", WIDth="1", STARt="2", STOP="3")

    def query(self, cmd):
        self.calls.append(cmd)
        if cmd.startswith("DISplay:"):
            return "1"
        if cmd.startswith("WFMOutpre:"):
            return dict(PT_Fmt="Y", BYT_Nr="2", BN_Fmt="RI", BYT_Or="MSB", NR_Pt=str(self.n),
                        XZEro="-1", XINcr="0.5", PT_Off="0", XUNit="s", YMUlt="0.5", YOFf="1",
                        YZEro="0", YUNit="A" if self.values["SOUrce"] == "CH2" else "V")[cmd[10:-1]]
        if cmd == "DATa:SOUrce:AVAILable?":
            return "CH1,CH2,CH3,CH4"
        if cmd.startswith("DATa:"):
            return self.values[cmd[5:-1]]
        return {"*IDN?": "TEKTRONIX,MSO44B,MOCK,1", "HEADer?": "0",
                "ACQuire:STATE?": str(int(self.running)), "ACQuire:STOPAfter?": self.mode,
                "ACQuire:NUMACq?": "2", "TRIGger:STATE?": "READY", "*OPC?": "1",
                "HORizontal:RECOrdlength?": str(self.n)}[cmd]

    def write(self, cmd):
        self.calls.append(cmd)
        if cmd.startswith("DATa:"):
            key, value = cmd[5:].split()
            self.values[key] = value
        elif cmd.startswith("ACQuire:STATE "):
            self.running = cmd.endswith("RUN")

    def query_raw(self, cmd):
        self.calls.append(cmd)
        if cmd == "CURVe?":
            if self.values["SOUrce"] == self.fail:
                raise IOError("record interrupted")
            return np.arange(self.n, dtype=">i2").tobytes()
        if cmd.startswith("FILESystem:READFile"):
            assert not self.running
            buf = io.BytesIO()
            Image.new("RGB", (1, 1)).save(buf, "PNG")
            return buf.getvalue()
        raise AssertionError(cmd)

    def close(self):
        pass


class Workflow(unittest.TestCase):
    def setUp(self):
        self.bus = Replay()
        self.initial = self.bus.values.copy()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(server, HOST="mock", SERIAL="MOCK", OUTPUT=self.folder))
        self.enterContext(patch.object(Scope, "open", return_value=Scope.from_transport(self.bus)))

    def test_capture_npz_and_png(self):
        result = server.scope_capture(["CH1", "CH2"], output="npz", screenshot=True, wait_single_s=0)
        with np.load(result["file"], allow_pickle=False) as data:
            self.assertEqual(json.loads(str(data["metadata"]))["channels"]["CH2"]["unit"], "A")
            np.testing.assert_allclose(data["CH1_time"], [-1, -.5, 0, .5])
            np.testing.assert_allclose(data["CH2_value"], [-.5, 0, .5, 1])
        self.assertEqual(Path(result["file"]).with_suffix(".png"), Path(result["screenshot"]))
        self.assertTrue(Path(result["screenshot"]).exists())
        self.assertEqual(self.bus.values, self.initial)
        self.assertEqual(self.bus.calls.count("DATa:SOUrce?"), 1)
        self.assertEqual(self.bus.calls.count("CURVe?"), 2)
        self.assertEqual(self.bus.calls.count("*IDN?"), 1)

    def test_existing_csv_layout_and_query_budget(self):
        self.bus.n = 16385
        result = server.scope_capture(["CH1", "CH2", "CH3", "CH4"])
        path = Path(result["file"])
        self.assertTrue(path.read_text().startswith("CH1_time_s,CH1_V,CH2_time_s,CH2_A,"))
        data = np.loadtxt(path, delimiter=",", skiprows=1)
        self.assertEqual(data.shape, (16385, 8))
        self.assertEqual(data[-1, -1], 8191.5)
        self.assertLess(len(self.bus.calls), 120)

    def test_armed_never_stops_or_exports(self):
        self.bus.running = True
        result = server.scope_capture(["CH1"], wait_single_s=0)
        self.assertEqual(result["outcome"], "still_armed")
        self.assertTrue(all(c.endswith("?") for c in self.bus.calls))
        self.assertFalse(list(self.folder.iterdir()))

    def test_summary_resumes_continuous_mode(self):
        self.bus.mode, self.bus.running = "RUNSTOP", True
        result = server.scope_capture(["CH2"], output="summary")
        self.assertTrue(self.bus.running)
        self.assertIsNone(result["file"])
        self.assertFalse(list(self.folder.iterdir()))
        stats = result["channels"]["CH2"]
        self.assertEqual(stats["max_time"], .5)
        self.assertEqual(stats["peak_to_peak"], 1.5)
        self.assertAlmostEqual(stats["rms"], np.sqrt(.375))

    def test_interrupted_second_channel_restores_scope_and_publishes_nothing(self):
        self.bus.mode, self.bus.running = "RUNSTOP", True
        self.bus.fail = "CH2"
        with self.assertRaises(IOError):
            server.scope_capture(["CH1", "CH2"])
        self.assertTrue(self.bus.running)
        self.assertEqual(self.bus.values, self.initial)
        self.assertFalse(list(self.folder.iterdir()))

    def test_quick_status_only(self):
        self.assertFalse(server.scope_status("acquisition")["running"])
        self.assertEqual(len(self.bus.calls), 6)

    def test_binary_payload_keeps_lf_and_rejects_truncation(self):
        tp = object.__new__(VisaTransport)
        tp._inst = Mock(read_termination="\n")
        tp._inst.read_raw.return_value = b"#13\nA\n"
        self.assertEqual(tp.read_raw(), b"\nA\n")
        tp._inst.read_raw.return_value = b"#16A\n"
        with self.assertRaises(TransportError):
            tp.read_raw()
        self.assertEqual(tp._inst.read_termination, "\n")

    def test_failed_visa_open_closes_manager(self):
        import pyvisa
        with patch.object(pyvisa, "ResourceManager") as manager:
            rm = manager.return_value
            rm.open_resource.side_effect = OSError("unplugged")
            with self.assertRaises(OSError):
                VisaTransport("mock", timeout_ms=3000)
            rm.open_resource.assert_called_once_with("mock", open_timeout=3000)
            rm.close.assert_called_once()

    def test_cancel_wait_does_not_send_queued_force(self):
        import asyncio
        import anyio
        self.bus.running = True
        async def check():
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(server.mcp.call_tool, "scope_acquire", {"action":"wait", "timeout_s":3})
                with anyio.fail_after(1):
                    while "ACQuire:STATE?" not in self.bus.calls:
                        await anyio.sleep(.01)
                tasks.start_soon(server.mcp.call_tool, "scope_acquire", {"action":"force"})
                await anyio.sleep(.02)
                tools = await server.mcp.list_tools()
                self.assertEqual({t.name for t in tools}, {"scope_status", "scope_channel", "scope_timebase",
                    "scope_edge", "scope_acquire", "scope_capture", "scope_screenshot"})
                tasks.cancel_scope.cancel()
        asyncio.run(check())
        self.assertTrue(self.bus.running)
        self.assertNotIn("TRIGger FORCe", self.bus.calls)
        self.assertEqual(self.bus.calls.count("*IDN?"), 1)

"""Offline contract and cancellation checks. No hardware drivers required."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import anyio
import bench


class Contracts(unittest.TestCase):
    def test_can_session(self):
        can = bench.load("canable", bench.ROOT)
        adapter = Mock()
        adapter.info.serial = "B"
        driver = Mock()
        driver.list_devices.return_value = [
            SimpleNamespace(serial="A", error="busy", channel=0),
            SimpleNamespace(serial="B", error=None, channel=0)]
        driver.open_can.return_value = adapter
        with patch.object(can, "driver", return_value=driver):
            with self.assertRaises(ValueError):
                can.session("open")
            self.assertEqual(can.session("open", bitrate=500000)["serial"], "B")
            self.assertEqual(driver.open_can.call_args.kwargs["serial"], "B")
            with self.assertRaises(ValueError):
                can.receive(can_id=2048, extended=False)
            adapter.recv_event.assert_not_called()
            adapter.close.side_effect = RuntimeError("unplugged")
            with self.assertRaises(RuntimeError):
                can.session("close")
            self.assertIsNone(can.bus)

    def test_output_consent_and_readback(self):
        power = bench.load("drk10020", bench.ROOT)
        unit = Mock()
        driver = Mock()
        driver.connect.side_effect = lambda port: nullcontext(unit)
        state = dict(voltage=12., current=1., enabled=False)
        unit.settings.return_value = state
        with patch.object(power, "driver", return_value=driver):
            with self.assertRaises(ValueError):
                power.enable("fake", 13., 1.)
            unit.enable.assert_not_called()
            unit.set_target.assert_not_called()
            unit.enable.return_value = state
            with self.assertRaises(RuntimeError):
                power.enable("fake", 12., 1.)
            unit.enable.assert_called_once()
            state["enabled"] = True
            with self.assertRaises(ValueError):
                power.set_target("fake", 10., 1.)
            unit.set_target.assert_called_once()

    def test_cancelled_waiters_never_dispatch(self):
        async def check():
            for name, (file, tool, args) in bench.SERVERS.items():
                server = bench.load(name, bench.ROOT)
                self.assertEqual(len(await server.mcp.list_tools()), {
                    "canable": 3, "drk10020": 5, "jlink": 8, "tek-scope": 7, "xds110": 7}[name])
                async def invoke():
                    await server.mcp.call_tool(tool, args)
                with patch.object(anyio.to_thread, "run_sync", new=Mock()) as worker:
                    async with server._dispatch:
                        async with anyio.create_task_group() as tasks:
                            tasks.start_soon(invoke)
                            await anyio.sleep(.02)
                            tasks.cancel_scope.cancel()
                    worker.assert_not_called()
        anyio.run(check)


if __name__ == "__main__":
    unittest.main()

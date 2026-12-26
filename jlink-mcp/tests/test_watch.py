"""Offline watch contract and reproducible comparison, no J-Link required."""
import json
import unittest
from unittest.mock import Mock, patch

from pydantic import TypeAdapter, ValidationError

from jlink_mcp import api_models as m
from jlink_mcp.profiles import ProjectProfile
from jlink_mcp.service import DebugService


BASE = 0x20000000


def field(address, size=4, kind="unsigned"):
    return dict(address=address, size=size, type=dict(kind=kind, size=size))


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.s = DebugService()
        self.s.session_id = "s"
        self.s.target = dict(chip="GD32C103CB", architecture="cortex-m")
        self.s.image_match = dict(status="matched")
        self.s.profile = ProjectProfile(name="test", chip="test", regions=[
            dict(name="ram", address=BASE, size=128, kind="ram"),
            dict(name="second", address=BASE+128, size=128, kind="ram"),
            dict(name="code", address=0x08000000, size=128, kind="flash")])
        self.s.probe = Mock()
        self.s.probe.halted.return_value = False
        self.s.symbols = Mock()
        self.fields = {f"s{i}": field(BASE + 4*i) for i in range(40)}
        self.s.symbols.variable.side_effect = self.fields.__getitem__
        self.io = self.s.probe.memory_read
        self.io.side_effect = lambda address, count, nbits: [(address-BASE)//4+i for i in range(count)]
        manager = patch("jlink_mcp.service.jlink_manager")
        manager.start().get_jlink.return_value = self.s.probe
        self.addCleanup(manager.stop)
        gdb = patch("jlink_mcp.service.gdb_server_manager")
        gdb.start().is_running = False
        self.addCleanup(gdb.stop)

    def watch(self, items, **kw):
        return self.s.invoke("read", m.Watch(action="watch", session_id="s", items=items, **kw))

    def test_strict_schema(self):
        adapter = TypeAdapter(m.ReadRequest)
        valid = dict(action="watch", session_id="s", items=["s0"])
        self.assertIsInstance(adapter.validate_python(valid), m.Watch)
        for invalid in [dict(items=[]), dict(items=["a", "a"]), dict(items=[str(i) for i in range(65)]),
                        dict(items=[{"kind":"variable","name":"s0"}]), dict(require_match=False)]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                adapter.validate_python(dict(valid, **invalid))

    def test_interleaved_comparison(self):
        names = [f"s{i+offset}" for i in range(4) for offset in (0, 8, 16, 24)]
        old = self.s.invoke("read", m.ReadBatch(action="read", session_id="s", items=names, compact=True))
        self.assertEqual(self.io.call_count, 16)
        self.io.reset_mock()
        new = self.watch(names)
        self.assertEqual(new["planned_blocks"], 4)
        self.assertEqual([c.args for c in self.io.call_args_list], [(BASE + 32*i, 4) for i in range(4)])
        self.assertEqual(list(new["values"]), names)
        self.assertEqual(list(new["values"].values()), [x["data"]["value"] for x in old["items"]])
        self.assertEqual(new["errors"], {})
        self.assertFalse(new["atomic"])
        self.s.probe.halt.assert_not_called()
        self.s.probe.memory_write.assert_not_called()
        def size(obj):
            return len(json.dumps(obj, separators=(",", ":")).encode())
        self.assertLess(size(new), size(old) // 2)
        if __name__ == "__main__":
            print("mock read calls 16 -> 4, response bytes", size(old), "->", size(new))

    def test_partial_errors_keep_good_fields_and_no_reads_across_gaps(self):
        self.fields["flash"] = field(0x08000000)
        self.fields["struct"] = field(BASE+180, 24, "struct")
        self.io.side_effect = [[], [9]]
        result = self.watch(["s0", "flash", "s9", "bad", "struct", "s1"])
        self.assertFalse(result["success"])
        self.assertEqual(result["values"], {"s9": 9})
        self.assertEqual(result["errors"]["flash"]["code"], "RAM_REQUIRED")
        self.assertEqual(result["errors"]["struct"]["code"], "SCALAR_REQUIRED")
        self.assertEqual(set(result["errors"]), {"s0", "s1", "flash", "struct", "bad"})
        self.assertEqual([c.args for c in self.io.call_args_list], [(BASE, 2), (BASE+36, 1)])

    def test_width_and_region_boundaries(self):
        self.fields["tiny"] = field(BASE+122, 2)
        r = self.watch(["s32", "tiny", "s31"])
        self.assertTrue(r["success"])
        self.assertEqual([(c.args, c.kwargs["nbits"]) for c in self.io.call_args_list], [
            ((BASE+122, 1), 16), ((BASE+124, 1), 32), ((BASE+128, 1), 32)])

    def test_fresh_reads_and_invalidation(self):
        self.io.side_effect = [[7], [8]]
        self.assertEqual(self.watch(["s0"])["values"], {"s0": 7})
        self.assertEqual(self.watch(["s0"])["values"], {"s0": 8})
        self.s._invalidate()
        self.assertEqual(self.watch(["s0"])["error"]["code"], "IMAGE_NOT_MATCHED")
        self.assertEqual(self.io.call_count, 2)

    def test_halted_state_guards(self):
        self.assertEqual(self.watch(["s0"], consistency="halted")["error"]["code"], "REQUIRES_HALT")
        self.io.assert_not_called()
        self.s.probe.halted.side_effect = [True, True, True, False, False]
        changed = self.watch(["s0"], consistency="halted")
        self.assertEqual(changed["values"], {})
        self.assertEqual(changed["errors"]["s0"]["code"], "STATE_CHANGED")
        self.s.probe.halt.assert_not_called()


if __name__ == "__main__":
    unittest.main()

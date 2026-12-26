"""Offline regressions. Fake backends never create a TI process or access USB."""
import json
from pathlib import Path
import tempfile
import unittest

from xds110_mcp.backend import DebugError
from xds110_mcp.models import FlashSpan, Open, ReadRequest, SessionOp
from xds110_mcp.service import Debugger, unpack_values


class FakeBackend:
    def __init__(self, root):
        self.root = root
        self.calls = []
        self.closed = False
        self.close_error = None
        self.failure = None
        self.on_open = None
        self.disconnected_result = None
        self.corrupt_readback = False
        self.words = {a: a for a in range(0x1000, 0x1018)}

    def call(self, operation, **params):
        self.calls.append(operation)
        if self.failure and operation == self.failure[0]:
            raise self.failure[1]
        if operation == "checks":
            return self.check_reply
        if operation == "halt":
            return {"connected":True,"halted":True}
        if operation == "open":
            if self.on_open:
                self.on_open()
            return {"state": {"connected": True, "halted": True}}
        if operation == "close":
            return {"closed": True}
        if operation == "status":
            return self.disconnected_result or {"connected": True, "halted": True}
        if operation == "program":
            for sector, address in (("H", 0x1000), ("G", 0x1008), ("E", 0x1010)):
                if sector in params["sectors"]:
                    for a in range(address, address + 8):
                        self.words[a] = 0xffff
            raw = Path(params["path"]).read_bytes()
            for offset in range(0, len(raw), 2):
                self.words[params["address"] + offset//2] = int.from_bytes(raw[offset:offset+2], "little")
            return {"programmed": True}
        if operation == "memory":
            values = [self.words[a] for a in range(params["address"], params["address"] + params["count"])]
            if self.corrupt_readback:
                values[0] ^= 1
            return {"values": values}
        raise AssertionError("Unexpected fake operation: " + operation)

    def close(self):
        self.closed = True
        if self.close_error:
            raise self.close_error


class DebuggerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="xds110-mcp-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/"target.ccxml").write_text('<configurations><cpu id="C28xx_0"><property id="GEL File" Value=""/></cpu></configurations>')
        self.symbols = self.root/"app.out"
        self.symbols.write_bytes(b"original symbols")
        self.profile_path = self.root/"profile.json"
        self.profile_path.write_text(json.dumps({
            "name": "offline", "ccxml": "target.ccxml", "core": "C28xx", "symbols": "app.out",
            "regions": [
                {"name": "H", "address": 0x1000, "count": 8, "page": 0, "kind": "flash", "sector": "H", "writable": True},
                {"name": "G", "address": 0x1008, "count": 8, "page": 0, "kind": "flash", "sector": "G", "writable": True},
                {"name": "E", "address": 0x1010, "count": 8, "page": 0, "kind": "flash", "sector": "E"},
            ],
        }))
        self.backend = FakeBackend(self.root)
        self.debug = Debugger(backend_factory=lambda _: self.backend)
        self.addCleanup(self.debug.close)
        self.open_request = Open(action="open", profile=str(self.profile_path))
        self.sid = self.debug.session(self.open_request)["session_id"]
        self.backend.calls.clear()

    def image_request(self, raw, *, address=0x1000, sectors=None, action="program", **kwargs):
        path = self.root/"image.bin"
        path.write_bytes(raw)
        return FlashSpan(session_id=self.sid, action=action, path=str(path), address=address,
                         sectors=["H"] if sectors is None else sectors, **kwargs)

    def assert_invalidated(self):
        self.assertIsNone(self.debug.backend)
        self.assertIsNone(self.debug.session_id)
        self.assertIsNone(self.debug.profile)
        self.assertIsNone(self.debug.profile_info)
        self.assertIsNone(self.debug.symbols_hash)
        self.assertFalse(self.debug.symbols_verified)
        self.assertTrue(self.backend.closed)

    def test_dss_preflight_list(self):
        from xds110_mcp.models import Check, SimpleControl
        self.debug.profile.checks=[Check(name="pins",address=0x1000,page=0,mask=0xfc,expected=0)]
        req=SimpleControl(session_id=self.sid,action="halt")
        for reply in ([],[{"name":"pins","value":4}],[{"name":"other","value":0}]):
            self.backend.check_reply=reply
            self.assertFalse(self.debug.invoke("control",req)["ok"])
            self.assertNotIn("halt",self.backend.calls)
        self.backend.check_reply=[{"name":"pins","value":3}]
        self.assertTrue(self.debug.control(req)["halted"])

    def test_failed_backup_leaves_no_placeholder(self):
        from xds110_mcp.models import Backup
        path=self.root/"backup.bin"
        req=Backup(session_id=self.sid,action="backup",path=str(path),address=0x1000,count=4)
        self.backend.failure=("memory",DebugError("READ","failed"))
        self.assertFalse(self.debug.invoke("firmware",req)["ok"])
        self.assertFalse(path.exists())
        self.backend.failure=None
        self.assertEqual(self.debug.firmware(req)["bytes"],8)

    def test_partial_sector_requests_fail_before_target_access(self):
        original = self.backend.words.copy()
        for address, size in ((0x1000, 2), (0x1000, 14), (0x1001, 14), (0x1000, 18)):
            with self.subTest(address=address, size=size):
                sectors = ["H", "G"] if size == 18 else ["H"]
                result = self.debug.invoke("firmware", self.image_request(bytes(size), address=address, sectors=sectors))
                self.assertEqual(result["error"]["code"], "PARTIAL_SECTOR")
                self.assertEqual(self.backend.calls, [])
                self.assertEqual(self.backend.words, original)

    def test_whole_sectors_program_and_read_back_without_changing_protected_flash(self):
        for size, sectors in ((16, ["H"]), (32, ["G", "H"])):
            with self.subTest(sectors=sectors):
                original = self.backend.words.copy()
                raw = bytes(range(size))
                self.debug.symbols_verified = True
                result = self.debug.firmware(self.image_request(raw, sectors=sectors))
                self.assertTrue(result["programmed"] and result["verified"])
                actual = b"".join(self.backend.words[a].to_bytes(2, "little") for a in range(0x1000, 0x1000+size//2))
                self.assertEqual(actual, raw)
                self.assertEqual({a: v for a, v in self.backend.words.items() if a >= 0x1000+size//2},
                                 {a: v for a, v in original.items() if a >= 0x1000+size//2})
                self.assertFalse(self.debug.symbols_verified)

    def test_incorrect_or_duplicate_sector_selection_never_programs(self):
        for sectors in ([], ["H", "H"], ["H", "G"], ["G"]):
            with self.subTest(sectors=sectors):
                result = self.debug.invoke("firmware", self.image_request(bytes(16), sectors=sectors))
                self.assertEqual(result["error"]["code"], "ERASE_SECTORS")
                self.assertEqual(self.backend.calls, [])

    def test_shared_erase_sector_cannot_hide_uncovered_or_protected_regions(self):
        self.debug.profile.regions[1].sector = "H"
        result = self.debug.invoke("firmware", self.image_request(bytes(16)))
        self.assertEqual(result["error"]["code"], "PARTIAL_SECTOR")
        self.debug.profile.regions[1].sector = "G"
        self.debug.profile.regions[2].sector = "H"
        result = self.debug.invoke("firmware", self.image_request(bytes(16)))
        self.assertEqual(result["error"]["code"], "PROTECTED_REGION")
        self.assertEqual(self.backend.calls, [])

    def test_protected_sector_never_programs(self):
        result = self.debug.invoke("firmware", self.image_request(bytes(16), address=0x1010, sectors=["E"]))
        self.assertEqual(result["error"]["code"], "PROTECTED_REGION")
        self.assertEqual(self.backend.calls, [])

    def test_partial_bin_verification_remains_supported(self):
        raw = self.backend.words[0x1001].to_bytes(2, "little")
        result = self.debug.firmware(self.image_request(raw, address=0x1001, action="verify", sectors=[]))
        self.assertTrue(result["verified"])
        self.assertFalse(result["programmed"])
        self.assertNotIn("program", self.backend.calls)

    def test_missing_flash_algorithm_rejects_before_target_access(self):
        self.debug.profile.required_program_files = ["missing.out"]
        result = self.debug.invoke("firmware", self.image_request(bytes(16)))
        self.assertEqual(result["error"]["code"], "FLASH_ALGORITHM_MISSING")
        self.assertEqual(self.backend.calls, [])

    def test_invalid_size_or_hash_rejects_before_target_access(self):
        for raw in (b"", b"x", bytes(2*1024*1024+2)):
            with self.subTest(size=len(raw)):
                result = self.debug.invoke("firmware", self.image_request(raw))
                self.assertEqual(result["error"]["code"], "IMAGE_SIZE")
        result = self.debug.invoke("firmware", self.image_request(bytes(16), sha256="0"*64))
        self.assertEqual(result["error"]["code"], "IMAGE_HASH")
        self.assertEqual(self.backend.calls, [])

    def test_readback_mismatch_never_reports_success(self):
        self.backend.corrupt_readback = True
        self.debug.symbols_verified = True
        result = self.debug.invoke("firmware", self.image_request(bytes(16)))
        self.assertEqual(result["error"]["code"], "VERIFY_FAILED")
        self.assertFalse(self.debug.symbols_verified)
        self.assertNotIn("resume", self.backend.calls)

    def test_disconnect_clears_identity_and_rejects_old_session(self):
        self.debug.symbols_verified = True
        self.backend.failure = ("status", DebugError("TARGET_DISCONNECTED", "No connected target"))
        result = self.debug.invoke("session", SessionOp(action="status", session_id=self.sid))
        self.assertEqual(result["error"]["code"], "TARGET_DISCONNECTED")
        self.assert_invalidated()
        request = ReadRequest(session_id=self.sid, items=[{"kind": "memory", "address": 0x1000, "page": 0, "count": 1}])
        result = self.debug.invoke("read", request)
        self.assertEqual(result["error"]["code"], "STALE_SESSION")
        self.assertEqual(self.backend.calls, ["status"])

    def test_false_connection_in_success_response_invalidates(self):
        for state in ({"connected": False, "halted": False}, {"state": {"connected": False}}):
            with self.subTest(state=state):
                if self.debug.backend is None:
                    self.debug.session(self.open_request)
                self.backend.disconnected_result = state
                result = self.debug.invoke("session", SessionOp(action="status", session_id=self.debug.session_id))
                self.assertEqual(result["error"]["code"], "TARGET_DISCONNECTED")
                self.assert_invalidated()

    def test_unknown_completion_is_not_retried_and_cleanup_cannot_mask_it(self):
        self.backend.failure = ("status", DebugError("BACKEND_TIMEOUT", "original timeout", completion_unknown=True))
        self.backend.close_error = OSError("cleanup failed")
        result = self.debug.invoke("session", SessionOp(action="status", session_id=self.sid))
        self.assertEqual(result["error"]["code"], "BACKEND_TIMEOUT")
        self.assertEqual(result["error"]["message"], "original timeout")
        self.assertTrue(result["error"]["completion_unknown"])
        self.assert_invalidated()
        self.assertEqual(self.backend.calls, ["status"])

    def test_ordinary_ti_error_keeps_a_valid_session(self):
        self.backend.failure = ("status", DebugError("TI_ERROR", "invalid operation"))
        result = self.debug.invoke("session", SessionOp(action="status", session_id=self.sid))
        self.assertEqual(result["error"]["code"], "TI_ERROR")
        self.assertEqual(self.debug.session_id, self.sid)
        self.assertFalse(self.backend.closed)
        self.backend.failure = None

    def test_explicit_close_clears_identity_even_when_process_cleanup_fails(self):
        self.backend.close_error = OSError("cleanup failed")
        result = self.debug.invoke("session", SessionOp(action="close", session_id=self.sid))
        self.assertFalse(result["ok"])
        self.assert_invalidated()

    def test_failed_ti_close_preserves_original_error_and_clears_identity(self):
        self.backend.failure = ("close", DebugError("TI_ERROR", "disconnect failed"))
        self.backend.close_error = OSError("cleanup failed")
        result = self.debug.invoke("session", SessionOp(action="close", session_id=self.sid))
        self.assertEqual(result["error"]["message"], "disconnect failed")
        self.assert_invalidated()

    def test_changed_or_missing_symbols_during_open_close_the_backend(self):
        for remove in (False, True):
            with self.subTest(remove=remove):
                self.debug.close()
                self.symbols.write_bytes(b"original symbols")
                self.backend.closed = False
                self.backend.on_open = self.symbols.unlink if remove else lambda: self.symbols.write_bytes(b"new symbols")
                result = self.debug.invoke("session", self.open_request)
                self.assertFalse(result["ok"])
                if not remove:
                    self.assertEqual(result["error"]["code"], "SYMBOLS_CHANGED")
                self.assert_invalidated()

    def test_reopen_creates_a_new_identity_and_requires_symbol_verification(self):
        self.debug.symbols_verified = True
        self.debug.close()
        opened = self.debug.session(self.open_request)
        self.assertNotEqual(opened["session_id"], self.sid)
        self.assertFalse(opened["symbols_verified"])
        result = self.debug.invoke("session", SessionOp(action="status", session_id=self.sid))
        self.assertEqual(result["error"]["code"], "STALE_SESSION")


class MemoryConversionTests(unittest.TestCase):
    def test_native_width_returns_independent_values_for_both_endians(self):
        for unit in (8, 16):
            for endian in ("little", "big"):
                with self.subTest(unit=unit, endian=endian):
                    words = [0, 1, (1 << unit)-1]
                    result = unpack_values(words, unit, unit, endian)
                    self.assertEqual(result, words)
                    result[0] = 7
                    self.assertEqual(words[0], 0)

    def test_wider_reads_preserve_endian_and_element_boundaries(self):
        cases = [
            ([0x1234, 0x5678, 0x9abc, 0xdef0], 32, 16, "little", [0x56781234, 0xdef09abc]),
            ([0x1234, 0x5678, 0x9abc, 0xdef0], 32, 16, "big", [0x12345678, 0x9abcdef0]),
            ([0x1234, 0x5678, 0x9abc, 0xdef0], 64, 16, "little", [0xdef09abc56781234]),
            ([0x12, 0x34], 16, 8, "big", [0x1234]),
            ([0x12, 0x34], 16, 8, "little", [0x3412]),
        ]
        for words, width, unit, endian, expected in cases:
            with self.subTest(width=width, unit=unit, endian=endian):
                self.assertEqual(unpack_values(words, width, unit, endian), expected)


if __name__ == "__main__":
    unittest.main()

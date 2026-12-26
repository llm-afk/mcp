"""Exercise the JSON-lines error contract without launching Java."""
from collections import deque
import io
import queue
import threading
import unittest
from unittest.mock import Mock

from xds110_mcp.backend import Backend, DebugError


class BackendTests(unittest.TestCase):
    def backend(self, response=None):
        backend = Backend.__new__(Backend)
        backend.process = Mock()
        backend.process.poll.return_value = None
        backend.process.stdin = io.BytesIO()
        backend.responses = queue.Queue()
        if response is not None:
            backend.responses.put(response)
        backend.sequence = 0
        backend.lock = threading.Lock()
        backend.logs = deque(["TI detail"], maxlen=80)
        backend.close = Mock()
        return backend

    def test_structured_disconnect_code_reaches_the_service(self):
        backend = self.backend({"id": 1, "ok": False, "code": "TARGET_DISCONNECTED", "error": "No connected target"})
        with self.assertRaises(DebugError) as caught:
            backend.call("read_batch")
        self.assertEqual(caught.exception.code, "TARGET_DISCONNECTED")
        self.assertFalse(caught.exception.completion_unknown)
        self.assertIn("TI detail", str(caught.exception))

    def test_legacy_error_response_still_uses_ti_error(self):
        backend = self.backend({"id": 1, "ok": False, "error": "invalid variable"})
        with self.assertRaises(DebugError) as caught:
            backend.call("read_batch")
        self.assertEqual(caught.exception.code, "TI_ERROR")
        self.assertFalse(caught.exception.completion_unknown)

    def test_mutations_report_unknown_completion_on_ti_error(self):
        for operation in ("program", "write_memory", "write_register", "halt", "reset", "resume", "step",
                          "flash_boot", "breakpoint_set", "breakpoint_remove"):
            with self.subTest(operation=operation):
                backend = self.backend({"id": 1, "ok": False, "code": "TI_ERROR", "error": "failed"})
                with self.assertRaises(DebugError) as caught:
                    backend.call(operation)
                self.assertTrue(caught.exception.completion_unknown)

    def test_timeout_survives_cleanup_failure(self):
        backend = self.backend()
        backend.close.side_effect = OSError("cleanup failed")
        with self.assertRaises(DebugError) as caught:
            backend.call("status", timeout=0)
        self.assertEqual(caught.exception.code, "BACKEND_TIMEOUT")
        self.assertTrue(caught.exception.completion_unknown)
        backend.close.assert_called_once()

    def test_broken_pipe_survives_cleanup_failure(self):
        backend = self.backend()
        backend.process.stdin = Mock()
        backend.process.stdin.write.side_effect = BrokenPipeError("pipe closed")
        backend.close.side_effect = OSError("cleanup failed")
        with self.assertRaises(DebugError) as caught:
            backend.call("status")
        self.assertEqual(caught.exception.code, "BACKEND_EXITED")
        self.assertTrue(caught.exception.completion_unknown)

    def test_response_from_another_request_is_rejected(self):
        backend = self.backend({"id": 99, "ok": True, "data": {}})
        with self.assertRaises(DebugError) as caught:
            backend.call("status")
        self.assertEqual(caught.exception.code, "BACKEND_EXITED")
        self.assertTrue(caught.exception.completion_unknown)


if __name__ == "__main__":
    unittest.main()

"""No hardware or production configuration required."""

import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
import check_all as suite


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "用户 data"
        self.home.mkdir()
        self.p = self.home / "config.toml"

    def test_repeat(self):
        root = self.home / "项目 folder"
        with (
            patch.object(suite, "ROOT", root),
            patch.object(suite, "PY", root / ".venv/Scripts/python.exe"),
        ):
            suite.register(self.home)
            first = self.p.read_bytes()
            suite.register(self.home)
            self.assertEqual(first, self.p.read_bytes())
            entries = tomllib.loads(first.decode())["mcp_servers"]
            self.assertEqual(set(entries), set(suite.SERVICES))
            for name in entries:
                self.assertEqual(entries[name], suite.spec(name))

    def test_existing(self):
        exe = self.home / "dyno-bench-mcp.exe"
        exe.touch()
        before = f"""# preserve this
model = 'example'
[mcp_servers.dyno-bench]
command = '{exe}'
[mcp_servers.canable]
enabled = false
command = 'disabled'
[mcp_servers.jlink]
command = 'old/python.exe'
args = ['-m','jlink_mcp']
tool_timeout_sec = 123
[mcp_servers.jlink.env]
JLINK_LIB_PATH = 'custom.dll'
[mcp_servers.other]
url = 'http://localhost:1234'
"""
        self.p.write_bytes(before.encode())
        suite.register(self.home)
        after = self.p.read_text(encoding="utf8")
        self.assertIn("# preserve this", after)
        cfg = tomllib.loads(after)["mcp_servers"]
        for name in ("canable", "dyno-bench", "other"):
            self.assertEqual(cfg[name], tomllib.loads(before)["mcp_servers"][name])
        self.assertEqual(cfg["jlink"]["env"]["JLINK_LIB_PATH"], "custom.dll")
        self.assertEqual(cfg["jlink"]["tool_timeout_sec"], 123)
        self.assertEqual(cfg["jlink"]["command"], str(suite.PY))
        self.assertEqual(
            next(self.home.glob("*.before-mcp-*")).read_bytes(), before.encode()
        )

    def test_malformed(self):
        self.p.write_bytes(b"[bad")
        with self.assertRaises(Exception):
            suite.register(self.home)
        self.assertEqual(self.p.read_bytes(), b"[bad")


if __name__ == "__main__":
    unittest.main()

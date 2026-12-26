import io
import struct
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

import server as s


class Tests(unittest.TestCase):
    def test_frames(self):
        scope = s.Scope(Mock(), io.BytesIO(b"\n#14\n\x00\rA\n\nReady\n"))
        self.assertEqual(scope.block("WAV:DATA?", 4), b"\n\x00\rA")
        self.assertEqual(scope.ask("TRIG:STAT?"), "Ready")
        with self.assertRaises(EOFError):
            s.Scope(Mock(), io.BytesIO(b"#14x")).block("x", 4)
        with self.assertRaises(ValueError):
            s.Scope(Mock(), io.BytesIO(b"#15")).block("x", 4)

    def test_identity_guard(self):
        sock = Mock()
        dev = s.Scope(sock, io.BytesIO(b"Siglent Technologies,SDS1204X HD,other,1\n"))
        with self.assertRaises(RuntimeError):
            dev.identify("expected")
        sock.sendall.assert_called_once_with(b"*IDN?\n")

    def test_scaling(self):
        raw = bytearray(346)
        raw[:8] = b"WAVEDESC"
        struct.pack_into("<i", raw, 116, 40000)
        struct.pack_into("<fff", raw, 156, 1, -1.5, 7680)
        struct.pack_into("<h", raw, 172, 16)
        struct.pack_into("<fd", raw, 176, 5e-10, 480e-9)
        struct.pack_into("<f", raw, 328, 10)
        n, dt, delay, bits, gain, offset = s.preamble(raw)
        self.assertEqual((n, bits), (40000, 16))
        self.assertAlmostEqual(-11520 * gain - offset, 0)
        self.assertAlmostEqual(delay - n * dt / 2, -9.52e-6, places=11)
        with self.assertRaises(ValueError):
            s.preamble(raw[:30])

    def test_restore_on_error(self):
        dev = Mock()
        state = {"SOUR":"C2", "BYT":"MSB", "WIDT":"BYTE", "STAR":"10", "INT":"2", "POIN":"40"}
        before = state.copy()
        dev.ask.side_effect = lambda c: state[c[4:-1]]
        def write(c):
            k, v = c[4:].split()
            state[k] = v
        dev.send.side_effect = write
        with self.assertRaises(ValueError), s.transfer(dev):
            dev.send("WAV:SOUR C1")
            raise ValueError("bad data")
        self.assertEqual(state, before)

    def test_controls(self):
        dev = Mock()
        with patch.object(s, "connect", return_value=nullcontext(dev)), patch.object(s, "trigger"):
            s.sds_edge("C2", 1.2, "fall")
            self.assertEqual([c.args[0] for c in dev.send.call_args_list],
                ["TRIG:TYPE EDGE", "TRIG:EDGE:SOUR C2", "TRIG:EDGE:SLOP FALLing", "TRIG:EDGE:LEV 1.2"])
            for action, expected in (("single","TRIG:MODE SING"), ("stop","TRIG:STOP"),
                                     ("run","TRIG:RUN"), ("force","TRIG:MODE FTRIG")):
                s.sds_acquire(action)
                dev.send.assert_called_with(expected)

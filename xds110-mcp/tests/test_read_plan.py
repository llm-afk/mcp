"""Offline read plans. No TI runtime, process, USB or hardware needed."""
import json
import statistics
import timeit
import unittest

from xds110_mcp.models import ReadRequest, Profile
from xds110_mcp.service import Debugger, native_bytes


def memory(address, count=1, **fields):
    return dict(kind="memory", address=address, count=count, **fields)


class MemoryBackend:
    def __init__(self):
        self.blocks = []
        self.words = {}
        self.shorten = False

    def call(self, op, items, **kwargs):
        assert op == "read_batch"
        self.blocks = items
        replies = []
        for item in items:
            if item["kind"] == "memory":
                start = item["address"]
                values = [self.words.get(n,n) for n in range(start,start+item["count"])]
                replies.append(dict(values=values[:-1] if self.shorten else values))
            else:
                replies.append(dict(value="PC"))
        return {"items":replies}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.debug = Debugger()
        self.debug.backend = self.backend = MemoryBackend()
        self.debug.session_id = "offline"
        self.debug.profile = Profile(name="offline",ccxml="unused",core="cpu",regions=[
            dict(name="RAM",address=0,count=8192,page=1,kind="ram"),
            dict(name="R2",address=8192,count=4,page=1,kind="ram"),
            dict(name="IO",address=8196,count=4,page=1,kind="peripheral"),
            dict(name="code",address=0,count=8192,page=0,kind="flash"),
        ])

    def read(self, *items, consistency="live"):
        return self.debug.read(ReadRequest(session_id="offline",items=list(items),
                                           consistency=consistency))["items"]

    def test_consecutive_mixed_width(self):
        result = self.read(memory(0),memory(1,width=32),memory(3))
        self.assertEqual([r["values"] for r in result],[[0],[0x20001],[3]])
        self.assertNotIn("encoding",result[0]["item"])
        self.assertEqual([p["count"] for p in self.backend.blocks],[4])

    def test_do_not_merge_gaps_repeats_regions_io_pages_and_registers(self):
        items = [memory(0),memory(2),memory(2),memory(3,page=0),
                 dict(kind="register",name="PC"),memory(4,page=0),
                 memory(8191),memory(8192),memory(8196),memory(8197)]
        self.read(*items,consistency="halted")
        self.assertEqual(len(self.backend.blocks),len(items))

    def test_peripherals_use_scalar_reads_in_one_dss_request(self):
        self.read(memory(8196,4),memory(0,4))
        io,ram=self.backend.blocks
        self.assertTrue(io["single_words"])
        self.assertNotIn("single_words",ram)

    def test_no_dss_chunk_overflow(self):
        self.read(memory(0,4096),memory(4096,2))
        self.assertEqual(len(self.backend.blocks),2)

    def test_summary_distinguishes_flat_and_small_change(self):
        self.backend.words.update({0:0,1:0x3f80,2:1,3:0x3f80,4:65535,5:65535})
        a,b = self.read(memory(0,2,width=32,encoding="float32",output="summary"),
                        memory(4,2,encoding="int",output="summary"))
        self.assertEqual(a["summary"]["changes"],1)
        self.assertEqual(a["summary"]["peak_to_peak"],2**-23)
        self.assertEqual(b["summary"]["first"],-1)
        self.assertEqual(b["summary"]["changes"],0)
        self.assertNotIn("values",a)

    def test_validate_before_access(self):
        with self.assertRaises(ValueError):
            self.read(memory(0,encoding="float32"))
        with self.assertRaisesRegex(RuntimeError,"not fully covered"):
            self.read(memory(0),memory(8200))
        self.assertEqual(self.backend.blocks,[])

    def test_truncation_and_nonfinites_fail(self):
        self.backend.shorten = True
        with self.assertRaisesRegex(RuntimeError,"unexpected memory length"):
            self.read(memory(0),memory(1))
        self.backend.shorten = False
        self.backend.words.update({0:0,1:0x7f80})
        with self.assertRaisesRegex(RuntimeError,"NaN/Inf"):
            self.read(memory(0,width=32,encoding="float32"))

    def test_big_endian_on_byte_target(self):
        self.debug.profile.address_unit_bits=8
        self.debug.profile.endian="big"
        a,b=self.read(memory(0,width=32),memory(4,width=16))
        self.assertEqual(a["values"],[0x00010203])
        self.assertEqual(b["values"],[0x0405])
        self.assertEqual(len(self.backend.blocks),1)


def benchmark():
    test=PlanTests()
    test.setUp()
    test.read(*(memory(i) for i in range(32)))
    print("DSS read blocks for 32 adjacent RAM fields:",len(test.backend.blocks))
    for output in ("values","summary"):
        data=test.read(memory(0,4096,output=output))
        print(output,"JSON bytes",len(json.dumps(data,separators=(",",":")).encode()))
    words=list(range(24576))
    old=lambda: b"".join(v.to_bytes(2,"little") for v in words)
    new=lambda: native_bytes(words,16,"little")
    assert old()==new()
    for fn in (old,new):
        print("48 KiB host pack median ms",round(statistics.median(
            timeit.repeat(fn,number=30,repeat=7))*1000/30,3))


if __name__=="__main__":
    benchmark()

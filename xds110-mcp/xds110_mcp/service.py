"""Serialized debug sessions. All target mutations are explicit and never retried."""
import hashlib
from array import array
from itertools import pairwise
import math
import struct
import sys
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import threading
import tempfile
import uuid
from xml.etree import ElementTree

from .backend import Backend, DebugError, runtime
from .doctor import driver_status
from .models import Profile

VARIABLE = re.compile(r"(?:'[A-Za-z0-9_./\\-]+\.(?:c|cpp|cc)'::)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[\d+\])*",re.ASCII)

def variable_name(name):
    if not VARIABLE.fullmatch(name):
        raise DebugError("INVALID_VARIABLE","Use a global.member[index] path, optionally qualified by 'file.c'::")
    return name

def load_profile(path):
    source = Path(path).expanduser().resolve(strict=True)
    if source.stat().st_size > 65536:
        raise ValueError("Profile exceeds 64 KiB")
    data = source.read_bytes()
    profile = Profile.model_validate(json.loads(data.decode("utf-8-sig")))
    for name in ("ccxml","symbols","ccs_root"):
        value = getattr(profile,name)
        if value:
            setattr(profile,name,str((source.parent/value).resolve()))
    if not Path(profile.ccxml).is_file():
        raise ValueError("Target configuration does not exist")
    if profile.symbols and not Path(profile.symbols).is_file():
        raise ValueError("Symbol file does not exist. Set this project's OUT/ELF path in the profile.")
    return profile,dict(path=str(source),sha256=hashlib.sha256(data).hexdigest())

def span_regions(profile,address,count,page,*,write=False,kind=None):
    """Require coverage on the selected page, across contiguous permitted regions."""
    end = address + count
    if end > 0x100000000:
        raise DebugError("MEMORY_RANGE","Address exceeds the 32-bit target address space")
    cursor = address
    covered = []
    for region in sorted((r for r in profile.regions if r.page == page),key=lambda r:r.address):
        if region.address <= cursor < region.address+region.count:
            if write and not region.writable:
                raise DebugError("PROTECTED_REGION",region.name)
            if kind and region.kind != kind:
                raise DebugError("MEMORY_KIND","Expected "+kind+", found "+region.name)
            covered.append(region)
            cursor = min(end,region.address+region.count)
            if cursor == end:
                return covered
    raise DebugError("MEMORY_RANGE","Request is not fully covered by profile memory regions")

def native_bytes(words, unit_bits, endian):
    """Encode in one bounded contiguous buffer, including large Flash readbacks."""
    try:
        data = array("B" if unit_bits == 8 else "H", words)
    except (OverflowError, TypeError) as exc:
        raise DebugError("INVALID_READ", "Unexpected native word value") from exc
    if sys.byteorder != endian:
        data.byteswap()
    return data.tobytes()

def unpack_values(words,width,unit_bits,endian,encoding="uint"):
    if width == unit_bits and encoding == "uint":
        return list(words)
    raw = native_bytes(words, unit_bits, endian)
    code = {8:"B", 16:"H", 32:"I", 64:"Q"}[width]
    if encoding == "int":
        code = code.lower()
    if encoding == "float32":
        code = "f"
    fmt = ("<" if endian == "little" else ">") + str(len(raw) // (width // 8)) + code
    values = list(struct.unpack(fmt, raw))
    if encoding == "float32" and not all(map(math.isfinite, values)):
        raise DebugError("NONFINITE_FLOAT", "Float buffer contains NaN/Inf. Read as uint to inspect raw bits.")
    return values

def summarize(values):
    low, high = min(values), max(values)
    return dict(count=len(values), first=values[0], last=values[-1], min=low, max=high,
                peak_to_peak=high-low, min_index=values.index(low), max_index=values.index(high),
                changes=sum(a != b for a,b in pairwise(values)))

def validate_program_sectors(profile,address,count,sectors):
    """Require a BIN to cover every writable region in its erase sectors."""
    covered=span_regions(profile,address,count,0,write=True,kind="flash")
    required={r.sector for r in covered}
    if None in required or not required or len(set(sectors))!=len(sectors) or set(sectors)!=required:
        raise DebugError("ERASE_SECTORS","Select exactly the sectors touched by this BIN")
    for region in profile.regions:
        if region.sector not in required:
            continue
        if not region.writable:
            raise DebugError("PROTECTED_REGION",region.name)
        if region.kind!="flash" or region.page!=0:
            raise DebugError("ERASE_SECTORS","Erase sectors must describe page-0 Flash regions")
        if region.address<address or region.address+region.count>address+count:
            raise DebugError("PARTIAL_SECTOR","BIN must cover complete erase sectors, including "+region.name)

class Debugger:
    def __init__(self,backend_factory=Backend):
        self.factory = backend_factory
        self.backend = None
        self.session_id = None
        self.profile = None
        self.symbols_verified = False
        self.lock = threading.RLock()
        self.profile_info = None
        self.symbols_hash = None

    def _target(self,session_id):
        if not self.backend or session_id != self.session_id:
            raise DebugError("STALE_SESSION","No matching active session. Open a new session.")

    def _invalidate_session(self):
        backend,self.backend=self.backend,None
        self.session_id=None
        self.profile=None
        self.profile_info=None
        self.symbols_hash=None
        self.symbols_verified=False
        if backend:
            backend.close()

    def _call(self,operation,**params):
        try:
            result=self.backend.call(operation,**params)
            if operation=="checks" and isinstance(result,list):
                result={"checks":result}
            if not isinstance(result,dict):
                raise DebugError("BAD_RESPONSE","Unexpected DSS reply for "+operation)
            state=result.get("state",result)
            if isinstance(state,dict) and state.get("connected") is False:
                raise DebugError("TARGET_DISCONNECTED","Target connection lost. Open a new session.")
            return result
        except DebugError as err:
            if err.completion_unknown or err.code in {"BACKEND_EXITED","TARGET_DISCONNECTED"}:
                # Clear identity first; cleanup failures must not mask the target error.
                with suppress(Exception):
                    self._invalidate_session()
            raise

    def _halted(self):
        if not self._call("status")["halted"]:
            raise DebugError("HALT_REQUIRED","Call control halt explicitly before this operation.")

    def _checks(self):
        if self.profile.checks:
            checks=self.profile.checks
            rows=self._call("checks",checks=[c.model_dump() for c in checks],unit_bits=self.profile.address_unit_bits).get("checks")
            if not isinstance(rows,list) or len(rows)!=len(checks):
                raise DebugError("BAD_RESPONSE","Incomplete target preflight")
            for check,row in zip(checks,rows):
                if (not isinstance(row,dict) or row.get("name")!=check.name or
                    type(row.get("value")) is not int or row["value"] & check.mask != check.expected):
                    raise DebugError("CHECK_FAILED","Target check failed: "+check.name)

    def discover(self):
        with self.lock:
            try:
                root = runtime()
            except DebugError as err:
                return dict(runtime_ready=False,error=str(err))
            return dict(runtime_ready=True,runtime=str(root),xds110_usb=driver_status(),
                        address_units="Profile-defined native address units; C28x uses 16-bit words",
                        tools=["discover","session","read","write","control","inspect","firmware"],
                        active_session=self.session_id)

    def session(self,request):
        with self.lock:
            if request.action == "open":
                if self.backend:
                    raise DebugError("ALREADY_OPEN","Close the current session first")
                profile,identity = load_profile(request.profile)
                if request.connection!="configured":
                    xml=ElementTree.parse(profile.ccxml)
                    cleared=[cpu for cpu in xml.findall(".//cpu")
                        if any(p.get("id")=="GEL File" and p.get("Value")==""
                               for p in cpu.findall("property"))]
                    if not any(cpu.get("id","").removesuffix("_0")==profile.core.split("/")[-1].removesuffix("_0") for cpu in cleared):
                        raise DebugError("GEL_NOT_DISABLED","Live/polite attach requires an explicit empty GEL File override for this core. Use a prepared CCXML or explicitly select configured mode.")
                symbols_hash=hashlib.sha256(Path(profile.symbols).read_bytes()).hexdigest() if profile.symbols else None
                self.backend = self.factory(profile.ccs_root)
                try:
                    result = self._call("open",ccxml=profile.ccxml,core=profile.core,
                        symbols=profile.symbols,connection=request.connection)
                    if profile.symbols and hashlib.sha256(Path(profile.symbols).read_bytes()).hexdigest()!=symbols_hash:
                        raise DebugError("SYMBOLS_CHANGED","OUT/ELF changed while opening. Reopen the session.")
                except Exception:
                    with suppress(Exception):
                        self.close()
                    raise
                self.profile = profile
                self.profile_info = identity
                self.symbols_hash = symbols_hash
                self.session_id = uuid.uuid4().hex
                self.symbols_verified = False
                return dict(session_id=self.session_id,profile=identity,symbols_sha256=self.symbols_hash,
                            symbols_verified=False,address_unit_bits=profile.address_unit_bits,
                            connection=request.connection,**result)
            self._target(request.session_id)
            if request.action == "status":
                result=self._call("status")
                result["symbols_verified"]=self.symbols_verified
                return dict(session_id=self.session_id,profile=self.profile_info,symbols_sha256=self.symbols_hash,**result)
            return self.close()

    def close(self):
        with self.lock:
            if not self.backend:
                return {"closed":True}
            try:
                result=self._call("close")
            except Exception:
                with suppress(Exception):
                    self._invalidate_session()
                raise
            self._invalidate_session()
            return result

    def _memory_plan(self,item):
        unit = self.profile.address_unit_bits
        if item.width < unit or item.width % unit:
            raise DebugError("WORD_SIZE","Width must be a multiple of the target address unit")
        count = item.count*item.width//unit
        regions = span_regions(self.profile,item.address,count,item.page)
        region = regions[0] if len(regions)==1 and regions[0].kind != "peripheral" else None
        plan=dict(kind="memory",page=item.page,address=item.address,count=count)
        if count>1 and any(r.kind=="peripheral" for r in regions):
            # ADM C28x can mirror the even SOC register into the adjacent odd word on burst reads.
            plan["single_words"]=True
        return plan,region

    def read(self,request):
        with self.lock:
            self._target(request.session_id)
            total = sum(i.count*i.width//8 for i in request.items if i.kind=="memory")
            if total > 65536:
                raise DebugError("BATCH_SIZE","Memory batch exceeds 64 KiB")
            prepared=[]
            slices=[]
            previous_region=None
            for item in request.items:
                if item.kind=="memory":
                    plan,region = self._memory_plan(item)
                    # Keep exact access order. Never bridge gaps, peripherals, pages,
                    # registers or repeated samples. DSS chunks at 4096 address units.
                    if (region is not None and previous_region is region
                            and prepared[-1]["address"]+prepared[-1]["count"] == plan["address"]
                            and prepared[-1]["count"]+plan["count"] <= 4096):
                        offset = prepared[-1]["count"]
                        prepared[-1]["count"] += plan["count"]
                    else:
                        prepared.append(plan)
                        offset = 0
                    slices.append((len(prepared)-1, offset, plan["count"]))
                    previous_region=region
                    continue
                elif item.kind=="register":
                    if request.consistency!="halted":
                        raise DebugError("HALT_REQUIRED","CPU register reads require halted consistency")
                    prepared.append(dict(kind="register",name=item.name))
                else:
                    variable_name(item.name)
                    if not self.profile.symbols:
                        raise DebugError("NO_SYMBOLS","Profile has no OUT/ELF symbols")
                    if item.require_match and not self.symbols_verified:
                        raise DebugError("IMAGE_NOT_VERIFIED","Explicitly halt then use firmware verify_symbols")
                    prepared.append(dict(kind="variable",name=item.name))
                previous_region=None
                slices.append((len(prepared)-1, 0, 0))
            result=self._call("read_batch",items=prepared,consistency=request.consistency,
                              unit_bits=self.profile.address_unit_bits).get("items")
            if not isinstance(result,list) or len(result)!=len(prepared):
                raise DebugError("SHORT_BATCH","TI returned an unexpected read batch size")
            for plan,value in zip(prepared,result):
                if not isinstance(value,dict):
                    raise DebugError("BAD_RESPONSE","Malformed read item")
                if plan["kind"]=="memory" and (not isinstance(value.get("values"),list) or len(value["values"])!=plan["count"]):
                    raise DebugError("SHORT_READ","TI returned an unexpected memory length")
            output=[]
            for item,(index, offset, count) in zip(request.items,slices):
                value=result[index]
                fields=item.model_dump()
                if item.kind=="memory":
                    words=value["values"][offset:offset+count]
                    values=unpack_values(words,item.width,self.profile.address_unit_bits,self.profile.endian,item.encoding)
                    value=dict(address_unit_bits=self.profile.address_unit_bits,address_units=count)
                    if item.output=="summary":
                        value["summary"]=summarize(values)
                    else:
                        value["values"]=values
                    if item.output=="values" and item.encoding=="uint":
                        fields.pop("output")
                        fields.pop("encoding")
                if item.kind=="variable":
                    value["symbols_verified"] = self.symbols_verified
                output.append(dict(item=fields,**value))
            return dict(items=output,consistency=request.consistency)

    def write(self,request):
        with self.lock:
            self._target(request.session_id)
            self._halted()
            self._checks()
            item=request.item
            if item.kind=="register":
                self.symbols_verified=False
                self._call("write_register",name=item.name,value=item.value)
                actual = self._call("register",name=item.name)["value"] if request.verify else None
                if request.verify and int(actual,0)!=item.value:
                    raise DebugError("VERIFY_FAILED","Register readback differs")
                return dict(written=True,readback=actual,verified=request.verify)
            unit = self.profile.address_unit_bits
            if item.width<unit or item.width%unit or any(v<0 or v>=1<<item.width for v in item.values):
                raise DebugError("INVALID_VALUE","Memory width or integer range is invalid")
            raw=b"".join(v.to_bytes(item.width//8,self.profile.endian) for v in item.values)
            count=len(raw)*8//unit
            covered=span_regions(self.profile,item.address,count,item.page,write=True)
            if any(r.kind=="flash" for r in covered):
                raise DebugError("USE_FIRMWARE","Use firmware program to write Flash")
            values=[int.from_bytes(raw[k:k+unit//8],self.profile.endian) for k in range(0,len(raw),unit//8)]
            keep_match=item.page!=0 and all(r.kind=="ram" for r in covered)
            if not keep_match:
                self.symbols_verified=False
            self._call("write_memory",page=item.page,address=item.address,values=values,unit_bits=unit)
            if request.verify:
                actual=self._call("memory",page=item.page,address=item.address,count=count,unit_bits=unit,single_words=any(r.kind=="peripheral" for r in covered))["values"]
                if actual!=values:
                    self.symbols_verified=False
                    raise DebugError("VERIFY_FAILED","Memory readback differs")
            self._halted()
            return dict(written=True,address_units=count,verified=request.verify)

    def control(self,request):
        with self.lock:
            self._target(request.session_id)
            action=request.action
            if action=="halt":
                self._checks()
            if action in ("resume","step","reset","breakpoint_set","breakpoint_remove","flash_boot"):
                self._halted()
                self._checks()
            if action in ("reset","flash_boot"):
                self.symbols_verified=False
            if action=="flash_boot":
                if not self.profile.flash_boot:
                    raise DebugError("BOOT_NOT_CONFIGURED","Profile has no flash_boot RAM words")
                for check in self.profile.flash_boot:
                    span_regions(self.profile,check.address,1,check.page,write=True,kind="ram")
                return self._call("flash_boot",words=[c.model_dump() for c in self.profile.flash_boot],
                                  run=request.run,unit_bits=self.profile.address_unit_bits)
            data=request.model_dump(exclude={"action","session_id"})
            return self._call(action,timeout=35,**data)

    def inspect(self,request):
        with self.lock:
            self._target(request.session_id)
            if request.action=="breakpoint_types":
                return self._call("breakpoint_types")
            if not request.name:
                raise DebugError("INVALID_VARIABLE","Symbol name is required")
            variable_name(request.name)
            result=self._call("symbol",name=request.name)
            return dict(name=request.name,symbols_sha256=self.symbols_hash,symbols_verified=self.symbols_verified,**result)

    def _raw(self,address,count,page):
        regions=span_regions(self.profile,address,count,page)
        values=self._call("memory",address=address,count=count,page=page,unit_bits=self.profile.address_unit_bits,
                          single_words=any(r.kind=="peripheral" for r in regions),timeout=60).get("values")
        if not isinstance(values,list) or len(values)!=count:
            raise DebugError("SHORT_READ","TI returned an unexpected memory length")
        return native_bytes(values,self.profile.address_unit_bits,self.profile.endian)

    def firmware(self,request):
        with self.lock:
            self._target(request.session_id)
            if request.action=="verify_symbols":
                self._halted()
                self._checks()
                self.symbols_verified=False
                if not self.profile.symbols or hashlib.sha256(Path(self.profile.symbols).read_bytes()).hexdigest()!=self.symbols_hash:
                    raise DebugError("SYMBOLS_CHANGED","OUT/ELF changed. Reopen the session.")
                result=self._call("verify_symbols",timeout=60)
                self.symbols_verified=True
                return dict(symbols_sha256=self.symbols_hash,**result)
            if request.action=="backup":
                if request.consistency=="halted":
                    self._halted()
                path=Path(request.path).expanduser().resolve()
                path.parent.mkdir(parents=True,exist_ok=True)
                if path.exists():
                    raise FileExistsError(str(path))
                raw=self._raw(request.address,request.count,request.page)
                if request.consistency=="halted":
                    self._halted()
                with path.open("xb") as out:
                    out.write(raw);out.flush();os.fsync(out.fileno())
                return dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),consistency=request.consistency)
            path=Path(request.path).expanduser().resolve(strict=True)
            with path.open("rb") as image:
                expected=image.read(2*1024*1024+1)
            size=len(expected)
            unit_bytes=self.profile.address_unit_bits//8
            if size<1 or size%unit_bytes or size>2*1024*1024:
                raise DebugError("IMAGE_SIZE","BIN must be nonempty, aligned to target word size and at most 2 MiB")
            digest=hashlib.sha256(expected).hexdigest()
            if request.sha256 and request.sha256.lower()!=digest:
                raise DebugError("IMAGE_HASH","Local BIN does not match requested SHA256")
            count=size//unit_bytes
            if request.action=="program":
                validate_program_sectors(self.profile,request.address,count,request.sectors)
                for relative in self.profile.required_program_files:
                    dependency=(self.backend.root/relative).resolve()
                    if not dependency.is_relative_to(self.backend.root.resolve()) or not dependency.is_file():
                        raise DebugError("FLASH_ALGORITHM_MISSING","Offline runtime lacks "+relative+". Restore the complete vendor bundle and run setup.cmd.")
            else:
                span_regions(self.profile,request.address,count,0,kind="flash")
            if request.consistency=="halted":
                self._halted()
            if request.action=="program":
                self._checks()
                self.symbols_verified=False
                # DSS reopens the path for verify. Keep a stable copy across both operations.
                with tempfile.TemporaryDirectory(prefix="xds110-") as folder:
                    image=Path(folder)/"image.bin"
                    image.write_bytes(expected)
                    self._call("program",timeout=195,path=str(image),address=request.address,
                               sectors=request.sectors)
            actual=self._raw(request.address,count,0)
            if request.consistency=="halted":
                self._halted()
            if actual!=expected:
                self.symbols_verified=False
                raise DebugError("VERIFY_FAILED","Target Flash differs from the BIN")
            return dict(verified=True,programmed=request.action=="program",path=str(path),bytes=size,sha256=digest,
                        consistency=request.consistency)

    def invoke(self,name,request=None):
        try:
            result=getattr(self,name)(request) if request is not None else getattr(self,name)()
            return dict(ok=True,data=result)
        except (DebugError,ValueError,OSError) as err:
            return dict(ok=False,error=dict(code=getattr(err,"code","INVALID_REQUEST"),
                        message=str(err),completion_unknown=getattr(err,"completion_unknown",False)))

"""Strict tool requests. All addresses and counts use the target address unit."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

class Open(Model):
    action: Literal["open"]
    profile: str
    connection: Literal["polite", "live", "configured"] = "polite"

class SessionOp(Model):
    action: Literal["status", "close"]
    session_id: str

SessionRequest = Annotated[Open | SessionOp, Field(discriminator="action")]

class Memory(Model):
    kind: Literal["memory"]
    address: int = Field(ge=0, le=0xffffffff)
    count: int = Field(ge=1, le=4096)
    width: Literal[8, 16, 32, 64] = 16
    page: int = Field(default=1, ge=0, le=255)
    encoding: Literal["uint", "int", "float32"] = "uint"
    output: Literal["values", "summary"] = "values"

    @model_validator(mode="after")
    def encoding_width(self):
        if self.encoding == "float32" and self.width != 32:
            raise ValueError("float32 requires width=32")
        return self

class Register(Model):
    kind: Literal["register"]
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=64)

class Variable(Model):
    kind: Literal["variable"]
    name: str = Field(min_length=1, max_length=200)
    require_match: bool = True

Item = Annotated[Memory | Register | Variable, Field(discriminator="kind")]

class ReadRequest(Model):
    session_id: str
    items: list[Item] = Field(min_length=1, max_length=32)
    consistency: Literal["live", "halted"] = "live"

class MemoryWrite(Model):
    kind: Literal["memory"]
    address: int = Field(ge=0, le=0xffffffff)
    values: list[int] = Field(min_length=1, max_length=4096)
    width: Literal[8, 16, 32] = 16
    page: int = Field(default=1, ge=0, le=255)

class RegisterWrite(Model):
    kind: Literal["register"]
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=64)
    value: int = Field(ge=0, le=0xffffffff)

class WriteRequest(Model):
    session_id: str
    item: Annotated[MemoryWrite | RegisterWrite, Field(discriminator="kind")]
    verify: bool = True

class SimpleControl(Model):
    session_id: str
    action: Literal["halt", "resume", "step", "reset", "breakpoint_list"]

class Wait(Model):
    session_id: str
    action: Literal["wait"]
    timeout_ms: int = Field(default=1000, ge=1, le=30000)

class FlashBoot(Model):
    session_id: str
    action: Literal["flash_boot"]
    run: bool = False

class BreakSet(Model):
    session_id: str
    action: Literal["breakpoint_set"]
    address: int = Field(ge=0, le=0xffffffff)

class BreakRemove(Model):
    session_id: str
    action: Literal["breakpoint_remove"]
    breakpoint_id: int = Field(ge=0)

ControlRequest = Annotated[SimpleControl | Wait | FlashBoot | BreakSet | BreakRemove, Field(discriminator="action")]

class VerifySymbols(Model):
    session_id: str
    action: Literal["verify_symbols"]

class FlashSpan(Model):
    session_id: str
    action: Literal["verify", "program"]
    path: str
    address: int = Field(ge=0, le=0xffffffff)
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    sectors: list[str] = Field(default_factory=list, max_length=64)
    consistency: Literal["halted", "live"] = "halted"

    @model_validator(mode="after")
    def programming_is_halted(self):
        if self.action=="program" and self.consistency!="halted":
            raise ValueError("Programming requires halted consistency")
        return self

class Backup(Model):
    session_id: str
    action: Literal["backup"]
    address: int = Field(ge=0, le=0xffffffff)
    count: int = Field(ge=1, le=1048576)
    path: str
    page: int = Field(default=0, ge=0, le=255)
    consistency: Literal["halted", "live"] = "halted"

FirmwareRequest = Annotated[VerifySymbols | FlashSpan | Backup, Field(discriminator="action")]

class InspectRequest(Model):
    session_id: str
    action: Literal["symbol", "breakpoint_types"]
    name: str | None = None

class Region(Model):
    name: str
    address: int = Field(ge=0)
    count: int = Field(gt=0)
    page: int = Field(ge=0, le=255)
    kind: Literal["ram", "flash", "peripheral"]
    writable: bool = False
    sector: str | None = None

class Check(Model):
    name: str
    page: int = Field(default=1, ge=0, le=255)
    address: int = Field(ge=0)
    mask: int = Field(gt=0)
    expected: int = Field(ge=0)

class Profile(Model):
    version: Literal[1] = 1
    name: str
    ccxml: str
    core: str
    address_unit_bits: Literal[8, 16] = 16
    endian: Literal["little", "big"] = "little"
    symbols: str | None = None
    ccs_root: str | None = None
    regions: list[Region] = Field(min_length=1, max_length=64)
    checks: list[Check] = Field(default_factory=list, max_length=16)
    # Target-specific temporary RAM boot words. Empty for non-C28x devices.
    flash_boot: list[Check] = Field(default_factory=list, max_length=8)
    required_program_files: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def ranges(self):
        if any(r.address+r.count>0x100000000 for r in self.regions):
            raise ValueError("Memory region exceeds the 32-bit target address space")
        for page in {r.page for r in self.regions}:
            regions = sorted((r for r in self.regions if r.page == page), key=lambda r: r.address)
            if any(a.address+a.count > b.address for a,b in zip(regions,regions[1:])):
                raise ValueError("Memory regions overlap on one page")
        if len({r.name for r in self.regions}) != len(self.regions):
            raise ValueError("Memory region names must be unique")
        for check in self.checks+self.flash_boot:
            if check.mask >= 1<<self.address_unit_bits or check.expected & ~check.mask:
                raise ValueError("Check expected bits exceed mask")
        return self

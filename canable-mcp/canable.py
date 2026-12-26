"""Local bridge from the MCP canable interface to canable_sdk 0.3.0."""

import os
import struct
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
import canable_sdk as sdk

if sdk.__version__ != "0.3.0":
    raise ImportError("Check transport API before switching CANable SDK version")


def list_devices():
    return [
        NS(
            serial=d["serial_number"],
            product="CANable WinUSB",
            channel=0,
            channel_count=1,
            error=None,
        )
        for d in sdk.detect()
    ]


def Frame(can_id, data, *, extended, fd, brs, remote, remote_dlc):
    if remote or remote_dlc:
        raise ValueError("SDK 0.3.0 supports data TX only, not RTR")
    if fd and len(data) not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64):
        raise ValueError("Invalid CAN FD length")
    return sdk.CanFrame(can_id, data, is_fd=fd, brs=brs, is_extended=extended)


class Controller(sdk.Canable):
    def _connect(self):
        usb = super()._connect()
        if self.serial_number != self._preferred_serial_number:
            usb.close()
            raise OSError("CANable serial mismatch")
        return usb

    def _set(self, request, data):
        if request == 2:
            mode, flags = struct.unpack("<II", data)
            if mode == 1:
                # gs_usb channel flags: silent, loopback, one-shot.
                if self.extra & ~int(self.info["features"], 16):
                    raise OSError("CANable requested mode unavailable")
                data = struct.pack("<II", mode, flags | self.extra)
        super()._set(request, data)


class Bus:
    def __init__(self, serial, channel, bitrate, data_bitrate, one_shot):
        if not serial or channel != 0:
            raise ValueError("Select channel 0 and a unique serial")
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.dev = Controller(serial)
        mode = os.environ.get("CANABLE_LOCAL_MODE", "normal")
        self.silent = mode == "listen"
        self.dev.extra = (8 if one_shot else 0) | {
            "normal": 0,
            "listen": 1,
            "loopback": 3,
        }[mode]
        try:
            self.worker.submit(
                self.dev.open,
                bitrate=bitrate,
                fd=data_bitrate is not None,
                data_bitrate=data_bitrate or 4000000,
            ).result()
            self.info = NS(serial=self.dev.serial_number)
        except BaseException:
            self.worker.shutdown()
            raise

    def recv_event(self, timeout):
        f = self.worker.submit(self.dev.recv, timeout).result()
        if f is None:
            return None
        if f.is_error:
            return NS(kind="error", frame=None, error_id=f.can_id, error_data=f.data)
        frame = NS(
            arbitration_id=f.can_id,
            data=f.data,
            fd=f.is_fd,
            brs=f.brs,
            extended=f.is_extended,
            esi=None,
            remote=f.is_remote,
            remote_dlc=len(f.data) if f.is_remote else 0,
        )
        return NS(
            kind="frame",
            frame=frame,
            device_timestamp_us=None,
            host_timestamp_ns=f.timestamp_ns,
        )

    def send(self, frame, echo=False):
        if self.silent or echo:
            raise ValueError("Cannot send in silent mode or request TX echo")
        self.worker.submit(self.dev.send, frame).result()

    def close(self):
        try:
            self.worker.submit(self.dev.close).result()
        finally:
            self.worker.shutdown()


open_can = Bus

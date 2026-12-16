"""Direct Windows Portable Devices transport for the PortBridge inbox.

Run in a short-lived child so a stuck USB call has a hard deadline. The COM
interfaces are from PortableDeviceApi.h and PortableDeviceTypes.h in the
Windows SDK. Only paired jobs, state.bin and data.bin use this transport.
No Explorer copy engine, GUI prompts or third-party packages are involved.
"""
from contextlib import ExitStack, contextmanager
import ctypes as c
import json
from pathlib import Path
import re
import sys
import time
import uuid

P, U, W = c.c_void_p, c.c_uint32, c.c_wchar_p
ref = c.byref
GUID = c.c_ubyte * 16


def guid(value):
    return GUID.from_buffer_copy(uuid.UUID(value).bytes_le)


class Key(c.Structure):
    _fields_ = [("fmtid", GUID), ("pid", U)]


def prop(pid):
    return Key(guid("ef6b490d-5cd8-437a-affc-da8b60ee4a3c"), pid)


RESOURCE = Key(guid("e81e79be-34f0-41bf-b53f-f1a06ae87842"), 0)
CLIENT = Key(guid("204d9f0c-2292-4080-9f42-40664e70f859"), 2)
DESCRIPTION = Key(guid("01a3057a-74d6-4e80-bea7-dc4c212ce50a"), 7)
GENERIC = guid("0085e0a6-8d34-45d7-bc5c-447e59c73d48")
UNSPECIFIED = guid("30000000-ae6c-4804-98ba-c57b46965fe7")
MANAGER = ("0af10cec-2ecd-4b92-9581-34f6ae0637f3", "a1567595-4c2f-4574-a6fa-ecef917b9a40")
DEVICE = ("f7c0039a-4762-488a-b4b3-760ef9a1ba9b", "625e2df8-6392-4cf0-9ad1-3cfa5f17775c")
VALUES = ("0c15d503-d017-47ce-9016-7b3f978721cc", "6848f6f2-3155-4f86-b6f5-263eeeab3143")
KEYS = ("de2d022d-2480-43be-97f0-d1fa2cf98f4f", "dada2357-e0ad-492e-98db-dd61c53ba353")


class WpdError(OSError):
    def __init__(self, hr, label):
        self.hr = hr & 0xffffffff
        super().__init__(f"{label} failed, HRESULT 0x{self.hr:08x}")


def check(hr, label):
    if hr < 0:
        raise WpdError(hr, label)


def call(obj, slot, label, *args):
    # All arguments are explicit ctypes scalars or pointers. The first three
    # entries of every interface are IUnknown, followed by SDK declaration order.
    if not obj.value:
        raise OSError(f"Missing COM interface for {label}")
    table = c.cast(obj, c.POINTER(c.POINTER(P)))[0]
    types = [type(a) if isinstance(a, (U, W, c.c_uint64)) else P for a in args]
    fn = c.WINFUNCTYPE(c.c_int32, P, *types)(table[slot])
    hr = fn(obj, *args)
    if slot != 2:
        check(hr, label)
    return hr


def allocated_string(ptr):
    if not ptr:
        return ""
    try:
        return c.wstring_at(ptr)
    finally:
        c.windll.ole32.CoTaskMemFree(P(ptr))


class Session:
    def __init__(self, stack):
        self.stack = stack

    def own(self, raw):
        if not raw.value:
            raise OSError("Windows returned an empty COM pointer")
        self.stack.callback(call, raw, 2, "Release")
        return raw

    def create(self, spec):
        out = P()
        check(c.windll.ole32.CoCreateInstance(ref(guid(spec[0])), None, 1, ref(guid(spec[1])), ref(out)),
              "CoCreateInstance")
        return self.own(out)

    def interface(self, obj, slot, label, *args):
        out = P()
        call(obj, slot, label, *args, ref(out))
        return self.own(out)

    def devices(self):
        manager = self.create(MANAGER)
        count = U()
        call(manager, 3, "GetDevices", None, ref(count))
        if not count.value:
            return []
        ids = (P * count.value)()
        call(manager, 3, "GetDevices", ids, ref(count))
        return [allocated_string(ptr) for ptr in ids if ptr]

    def children(self, parent):
        enum = self.interface(self.content, 3, "EnumObjects", U(0), W(parent), None)
        while True:
            ptr, fetched = P(), U()
            call(enum, 3, "Next", U(1), ref(ptr), ref(fetched))
            if not fetched.value:
                break
            yield allocated_string(ptr.value)

    def names(self, object_id):
        values = self.interface(self.props, 5, "GetValues", W(object_id), self.keys)
        result = set()
        for key in (prop(12), prop(4), DESCRIPTION):
            ptr = P()
            try:
                call(values, 8, "GetStringValue", ref(key), ref(ptr))
            except OSError:
                continue
            result.add(allocated_string(ptr.value))
        return result

    def open(self, path):
        self.device = self.create(DEVICE)
        client = self.create(VALUES)
        call(client, 7, "SetClientName", ref(CLIENT), W("NX-PortBridge"))
        call(self.device, 3, "Open", W(path), client)
        self.stack.callback(call, self.device, 8, "Close")
        self.content = self.interface(self.device, 5, "Content")
        self.props = self.interface(self.content, 4, "Properties")
        self.resources = self.interface(self.content, 5, "Transfer")
        self.keys = self.create(KEYS)
        for key in (prop(12), prop(4), DESCRIPTION):
            call(self.keys, 5, "AddKey", ref(key))
        roots = [obj for obj in self.children("DEVICE") if "PortBridge" in self.names(obj)]
        if len(roots) != 1:
            raise OSError("Expected exactly one PortBridge storage")
        self.storage = roots[0]
        self.objects = {}
        for obj in self.children(self.storage):
            if len(self.objects) == 2:
                break
            try:
                names = self.names(obj)
            except WpdError as err:
                # WPD can remember a handle after the device consumed the inbox job.
                if err.hr == 0x80042009:
                    continue
                raise
            for name in names & {"state.bin", "data.bin"}:
                if name in self.objects:
                    raise OSError("Duplicate PortBridge object")
                self.objects[name] = obj
        if "state.bin" not in self.objects:
            raise OSError("Missing PortBridge state")

    @contextmanager
    def stream(self, name=None, attributes=None):
        raw, optimal = P(), U()
        if attributes is not None:
            call(self.content, 7, "CreateObjectWithPropertiesAndData", attributes, ref(raw), ref(optimal), None)
        else:
            call(self.resources, 5, "GetStream", W(self.objects[name]), ref(RESOURCE), U(0), ref(optimal), ref(raw))
        try:
            yield raw, min(1024 * 1024, optimal.value or 65536)
        finally:
            call(raw, 2, "Release")

    def read(self, name):
        size = 1024 if name == "state.bin" else 1 << 20
        result = bytearray()
        with self.stream(name) as (stream, block):
            buf = c.create_string_buffer(min(block, size))
            while len(result) < size:
                got = U()
                call(stream, 3, "Read", buf, U(min(len(buf), size-len(result))), ref(got))
                if not got.value:
                    raise OSError(f"Incomplete {name}")
                result.extend(buf.raw[:got.value])
        return bytes(result)

    def send(self, path):
        size = path.stat().st_size
        if not re.fullmatch(r"[a-f0-9]{32}\.bin", path.name) or not 124 <= size <= 512 << 20:
            raise ValueError("Invalid job name or length")
        attributes = self.create(VALUES)
        for key, value in ((3, self.storage), (4, path.stem), (12, path.name)):
            call(attributes, 7, "SetStringValue", ref(prop(key)), W(value))
        call(attributes, 13, "SetSize", ref(prop(11)), c.c_uint64(size))
        call(attributes, 27, "SetFormat", ref(prop(6)), ref(UNSPECIFIED))
        call(attributes, 27, "SetContentType", ref(prop(7)), ref(GENERIC))
        with path.open("rb") as src, self.stream(attributes=attributes) as (stream, block):
            while chunk := src.read(block):
                written = U()
                call(stream, 4, "Write", c.c_char_p(chunk), U(len(chunk)), ref(written))
                if written.value != len(chunk):
                    raise OSError("Incomplete WPD write")
            call(stream, 8, "Commit", U(0))


@contextmanager
def session():
    check(c.windll.ole32.CoInitializeEx(None, 0), "CoInitializeEx")
    try:
        with ExitStack() as stack:
            yield Session(stack)
    finally:
        c.windll.ole32.CoUninitialize()


def transfer(action, path=None):
    with session() as dev:
        devices = dev.devices()
        matches = [p for p in devices if "usb#vid_057e&pid_4000#" in p.lower() and
                   "#nxportbridge1#" in p.lower()]
        if len(matches) > 1:
            raise OSError("Connect only one PortBridge console")
        if action == "detect":
            if matches:
                return "bridge"
            return "dbi" if any("usb#vid_057e&pid_201d#" in p.lower() for p in devices) else "offline"
        if not matches:
            raise OSError("USB service unavailable. Open NX-PortBridge.")
        dev.open(matches[0])
        if action == "send":
            dev.send(path)
            deadline = time.monotonic() + 15
            while True:
                blob = dev.read("state.bin")
                if json.loads(blob[:992].rstrip(b"\0")).get("ack") == path.stem:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("No matching USB acknowledgement")
                time.sleep(.15)
            target = path.parent / "ack.bin"
        elif action in ("state", "data"):
            blob = dev.read(action + ".bin")
            target = path / (action + ".bin")
        else:
            raise ValueError("Unsupported WPD operation")
        with target.open("xb") as output:
            output.write(blob)
        return str(target)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        print(transfer(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else None))
    except (OSError, KeyError, ValueError) as err:
        print(err, file=sys.stderr)
        sys.exit(1)

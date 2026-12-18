# -*- coding: utf-8 -*-
"""Minimal pure-Python S7 (ISO-on-TCP / RFC1006) client for S7-1200/1500.

Read-only by design at this layer's CLI; write_bytes is used only by
plc_online.py after the SimMode/OutInhibited gate passes.

Supported absolute addresses:
  %DB1.DBX0.0  %DB1.DBB0  %DB1.DBW2  %DB1.DBD4
  %M0.0  %MB0  %MW2  %MD4
  %I0.0  %IB0  %IW2  %ID4        (read only)
  %Q0.0  %QB0  %QW2  %QD4        (read only; writes blocked by plc_online)
Optional type suffix: :BOOL :BYTE :SINT :USINT :WORD :INT :UINT
                      :DWORD :DINT :UDINT :REAL
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import sys
from dataclasses import dataclass

AREA_DB = 0x84
AREA_M = 0x83
AREA_I = 0x81
AREA_Q = 0x82
AREA_CODES = {"DB": AREA_DB, "M": AREA_M, "I": AREA_I, "Q": AREA_Q}

TYPE_INFO = {
    # type: (size, signed, fmt)
    "BOOL": (1, False, None),
    "BYTE": (1, False, "B"),
    "USINT": (1, False, "B"),
    "SINT": (1, True, "b"),
    "WORD": (2, False, ">H"),
    "UINT": (2, False, ">H"),
    "INT": (2, True, ">h"),
    "DWORD": (4, False, ">I"),
    "UDINT": (4, False, ">I"),
    "DINT": (4, True, ">i"),
    "REAL": (4, True, ">f"),
}


class S7Error(RuntimeError):
    pass


@dataclass
class S7Address:
    raw: str
    area: str
    db: int
    byte: int
    bit: int
    type_name: str

    @property
    def size(self) -> int:
        return TYPE_INFO[self.type_name][0]

    @property
    def fmt(self):
        return TYPE_INFO[self.type_name][2]

    @property
    def signed(self) -> bool:
        return TYPE_INFO[self.type_name][1]

    def to_dict(self) -> dict:
        return {
            "raw": self.raw, "area": self.area, "db": self.db,
            "byte": self.byte, "bit": self.bit, "type": self.type_name,
            "size": self.size,
        }


_DB_RE = re.compile(
    r"^DB(?P<db>\d+)\.(?P<sz>DBX|DBB|DBW|DBD)(?P<byte>\d+)(?:\.(?P<bit>\d+))?$",
    re.I,
)
_BIT_RE = re.compile(r"^(?P<area>[IMQ])(?P<byte>\d+)\.(?P<bit>\d+)$", re.I)
_SZ_RE = re.compile(r"^(?P<area>[IMQ])(?P<sz>[BWD])(?P<byte>\d+)$", re.I)


def _apply_type_override(addr_type: str, size: int, override: str | None,
                         display_format: str | None) -> str:
    if override:
        t = override.strip().upper()
        if t not in TYPE_INFO:
            raise ValueError(f"unsupported type override: {override}")
        if t == "BOOL":
            if addr_type != "BOOL":
                raise ValueError(":BOOL only valid for bit addresses")
            return t
        if addr_type == "BOOL":
            raise ValueError("numeric type on bit address; use B/W/D address")
        if TYPE_INFO[t][0] != size:
            raise ValueError(f"type {t} size {TYPE_INFO[t][0]} != address size {size}")
        return t
    if display_format:
        df = display_format.lower()
        if ("float" in df or "real" in df) and size == 4:
            return "REAL"
        if "signed" in df and "unsigned" not in df:
            return {1: "SINT", 2: "INT", 4: "DINT"}[size]
        if "unsigned" in df:
            return {1: "USINT", 2: "UINT", 4: "UDINT"}[size]
    return addr_type


def parse_address(text: str, display_format: str | None = None) -> S7Address:
    if not text or not str(text).strip():
        raise ValueError("empty address")
    s = str(text).strip()
    override = None
    if ":" in s:
        s, override = s.rsplit(":", 1)
        s = s.strip()
    if s.startswith("%"):
        s = s[1:].strip()
    m = _DB_RE.match(s)
    if m:
        db = int(m.group("db"))
        byte = int(m.group("byte"))
        sz = m.group("sz").upper()
        bit = 0
        if sz == "DBX":
            bit = int(m.group("bit") or 0)
            if not 0 <= bit <= 7:
                raise ValueError(f"bit out of range: {text}")
            base_type, size = "BOOL", 1
        else:
            if m.group("bit") is not None:
                raise ValueError(f"bit only allowed with DBX: {text}")
            base_type = {"DBB": "BYTE", "DBW": "WORD", "DBD": "DWORD"}[sz]
            size = TYPE_INFO[base_type][0]
        t = _apply_type_override(base_type, size, override, display_format)
        return S7Address(str(text), "DB", db, byte, bit, t)

    m = _BIT_RE.match(s)
    if m:
        area = m.group("area").upper()
        byte, bit = int(m.group("byte")), int(m.group("bit"))
        if not 0 <= bit <= 7:
            raise ValueError(f"bit out of range: {text}")
        t = _apply_type_override("BOOL", 1, override, display_format)
        return S7Address(str(text), area, 0, byte, bit, t)

    m = _SZ_RE.match(s)
    if m:
        area = m.group("area").upper()
        byte = int(m.group("byte"))
        sz = m.group("sz").upper()
        base_type = {"B": "BYTE", "W": "WORD", "D": "DWORD"}[sz]
        t = _apply_type_override(base_type, TYPE_INFO[base_type][0], override, display_format)
        return S7Address(str(text), area, 0, byte, 0, t)

    raise ValueError(f"unrecognized absolute S7 address: {text}")


def decode_value(raw: bytes, addr: S7Address):
    if addr.type_name == "BOOL":
        return bool(raw[0] & (1 << addr.bit))
    fmt = addr.fmt
    if len(raw) < addr.size:
        raise S7Error(f"short data for {addr.raw}: {len(raw)} < {addr.size}")
    if fmt == ">f":
        return round(struct.unpack(">f", raw[:4])[0], 6)
    return struct.unpack(fmt, raw[: addr.size])[0]


def encode_value(value, addr: S7Address) -> bytes:
    if addr.type_name == "BOOL":
        if isinstance(value, str):
            v = value.strip().upper() in ("TRUE", "1", "ON", "YES")
        else:
            v = bool(value)
        return b"\x01" if v else b"\x00"
    if isinstance(value, str):
        v = float(value) if addr.type_name == "REAL" else int(value, 0)
    else:
        v = value
    if addr.type_name == "REAL":
        return struct.pack(">f", float(v))
    size, signed, fmt = TYPE_INFO[addr.type_name]
    v = int(v)
    lo = -(1 << (size * 8 - 1)) if signed else 0
    hi = (1 << (size * 8 - 1)) - 1 if signed else (1 << (size * 8)) - 1
    if not lo <= v <= hi:
        raise ValueError(f"value {v} out of range for {addr.type_name}")
    return struct.pack(fmt, v)


class S7Client:
    def __init__(self, ip: str, port: int = 102, rack: int = 0, slot: int = 1,
                 timeout: float = 5.0, connection_type: int = 1):
        self.ip = ip
        self.port = port
        self.rack = rack
        self.slot = slot
        self.timeout = timeout
        self.connection_type = connection_type
        self.pdu = 240
        self.sock: socket.socket | None = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _recv_exact(self, n: int) -> bytes:
        assert self.sock is not None
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise S7Error("connection closed by peer")
            buf += chunk
        return buf

    def _recv_tpkt(self) -> bytes:
        hdr = self._recv_exact(4)
        if hdr[0] != 0x03:
            raise S7Error(f"not TPKT: {hdr.hex()}")
        length = int.from_bytes(hdr[2:4], "big")
        if length < 4 or length > 65535:
            raise S7Error(f"bad TPKT length: {length}")
        return hdr + self._recv_exact(length - 4)

    def _send_tpkt(self, payload: bytes):
        assert self.sock is not None
        self.sock.sendall(b"\x03\x00" + (len(payload) + 4).to_bytes(2, "big") + payload)

    def _send_dt(self, s7: bytes):
        self._send_tpkt(b"\x02\xf0\x80" + s7)

    def connect(self):
        self.sock = socket.create_connection((self.ip, self.port), self.timeout)
        self.sock.settimeout(self.timeout)
        # COTP Connection Request, remote TSAP = (type<<8) | (rack<<5) | slot
        tsap = ((self.connection_type & 0x0F) << 8) | ((self.rack & 0x1F) << 5) | (self.slot & 0x1F)
        cr = bytes([
            0x11, 0xE0, 0x00, 0x00, 0x00, 0x01, 0x00,
            0xC1, 0x02, 0x01, 0x00,
            0xC2, 0x02, (tsap >> 8) & 0xFF, tsap & 0xFF,
            0xC0, 0x01, 0x0A,
        ])
        self._send_tpkt(cr)
        resp = self._recv_tpkt()
        # COTP CC: TPKT(4) + LI(1) + PDU type 0xD0
        if len(resp) < 7 or resp[5] != 0xD0:
            raise S7Error(f"COTP connect refused: {resp.hex()}")
        # S7 setup communication
        setup = bytes.fromhex(
            "32 01 00 00 00 00 00 08 00 00 F0 00 00 01 00 01 03 C0".replace(" ", "")
        )
        self._send_dt(setup)
        r = self._recv_tpkt()
        # TPKT 4 + COTP 3 + S7 header 10 + params 8 = 25
        if len(r) >= 27 and r[7] == 0x32 and r[8] == 0x03:
            self.pdu = int.from_bytes(r[25:27], "big") or 240
        elif len(r) >= 19 and r[7] == 0x32 and r[8] == 0x02:
            raise S7Error("S7 setup communication refused")
        else:
            raise S7Error(f"unexpected setup response: {r.hex()}")
        return self

    def _check_ack(self, r: bytes):
        if len(r) < 19 or r[7] != 0x32:
            raise S7Error(f"bad S7 response: {r[:32].hex()}")
        if r[8] not in (0x02, 0x03):
            raise S7Error(f"unexpected S7 ROSCTR: {r[8]:#x}")
        err_class, err_code = r[17], r[18]
        if err_class or err_code:
            raise S7Error(f"S7 error class={err_class:#x} code={err_code:#x}")
        param_len = int.from_bytes(r[13:15], "big")
        data_len = int.from_bytes(r[15:17], "big")
        param = r[19:19 + param_len]
        data = r[19 + param_len:19 + param_len + data_len]
        return param, data

    def _build_read_request(self, ref: int, area_code: int, db: int, byte: int, length: int) -> bytes:
        addr = byte * 8  # byte transport, bit 0
        item = bytes([
            0x12, 0x0A, 0x10, 0x02,
            (length >> 8) & 0xFF, length & 0xFF,
            (db >> 8) & 0xFF, db & 0xFF,
            area_code,
            (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF,
        ])
        params = bytes([0x04, 0x01]) + item
        header = bytes([0x32, 0x01, 0x00, 0x00]) + ref.to_bytes(2, "big") + \
            len(params).to_bytes(2, "big") + b"\x00\x00"
        return header + params

    def read_bytes(self, area: str, db: int, byte: int, length: int) -> bytes:
        ref = 1
        req = self._build_read_request(ref, AREA_CODES[area], db, byte, length)
        self._send_dt(req)
        r = self._recv_tpkt()
        _param, data = self._check_ack(r)
        if len(data) < 4:
            raise S7Error(f"empty read data: {r.hex()}")
        rc = data[0]
        if rc != 0xFF:
            raise S7Error(f"S7 read item return code {rc:#x}")
        transport = data[1]
        bit_len = int.from_bytes(data[2:4], "big")
        nbytes = (bit_len + 7) // 8 if transport != 0x03 else max(1, bit_len)
        payload = data[4:4 + nbytes]
        if len(payload) < nbytes:
            raise S7Error("short read payload")
        return payload[:length]

    def write_bytes(self, area: str, db: int, byte: int, data: bytes) -> bool:
        if area not in ("DB", "M"):
            raise S7Error("write_bytes only permits DB or M area")
        ref = 2
        addr = byte * 8
        item = bytes([
            0x12, 0x0A, 0x10, 0x02,
            (len(data) >> 8) & 0xFF, len(data) & 0xFF,
            (db >> 8) & 0xFF, db & 0xFF,
            AREA_CODES[area],
            (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF,
        ])
        params = bytes([0x05, 0x01]) + item
        bit_len = len(data) * 8
        data_part = bytes([0x00, 0x04, (bit_len >> 8) & 0xFF, bit_len & 0xFF]) + data
        if len(data) % 2:
            data_part += b"\x00"
        header = bytes([0x32, 0x01, 0x00, 0x00]) + ref.to_bytes(2, "big") + \
            len(params).to_bytes(2, "big") + len(data_part).to_bytes(2, "big")
        self._send_dt(header + params + data_part)
        r = self._recv_tpkt()
        _param, resp_data = self._check_ack(r)
        if not resp_data or resp_data[0] != 0xFF:
            code = resp_data[0] if resp_data else -1
            raise S7Error(f"S7 write failed, return code {code:#x}")
        return True

    def read_address(self, addr: S7Address):
        area = addr.area
        if area == "I" and addr.type_name == "BOOL":
            raw = self.read_bytes("I", 0, addr.byte, 1)
            return decode_value(raw, addr)
        raw = self.read_bytes(area, addr.db, addr.byte, addr.size)
        return decode_value(raw, addr)

    def write_address(self, addr: S7Address, value):
        if addr.area not in ("DB", "M"):
            raise S7Error("write_address only permits DB/M area")
        if addr.area == "M" and addr.type_name == "BOOL":
            raise S7Error("M bit write not permitted; use an internal DB variable")
        if addr.type_name == "BOOL":
            cur = self.read_bytes(addr.area, addr.db, addr.byte, 1)[0]
            bit = 1 << addr.bit
            new = (cur | bit) if encode_value(value, addr) == b"\x01" else (cur & ~bit)
            return self.write_bytes(addr.area, addr.db, addr.byte, bytes([new]))
        return self.write_bytes(addr.area, addr.db, addr.byte, encode_value(value, addr))


def read_items(ip: str, addresses: list[str], rack: int = 0, slot: int = 1,
               timeout: float = 5.0, display_formats: dict | None = None,
               port: int = 102) -> dict:
    display_formats = display_formats or {}
    with S7Client(ip, port=port, rack=rack, slot=slot, timeout=timeout) as c:
        out = []
        for a in addresses:
            try:
                addr = parse_address(a, display_formats.get(a))
                out.append({"address": a, "ok": True, "value": c.read_address(addr),
                            "type": addr.type_name, "parsed": addr.to_dict()})
            except Exception as ex:
                out.append({"address": a, "ok": False, "error": str(ex)})
        return {"ip": ip, "rack": rack, "slot": slot, "items": out}


def main(argv=None):
    p = argparse.ArgumentParser(description="Pure-Python S7 read-only client (S7-1200/1500)")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read", help="read absolute addresses, read-only")
    r.add_argument("--ip", required=True)
    r.add_argument("--port", type=int, default=102)
    r.add_argument("--rack", type=int, default=0)
    r.add_argument("--slot", type=int, default=1)
    r.add_argument("--timeout", type=float, default=5.0)
    r.add_argument("--address", action="append", required=True)
    r.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        res = read_items(args.ip, args.address, args.rack, args.slot, args.timeout, port=args.port)
    except Exception as ex:
        print(json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False))
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for it in res["items"]:
            print(it)
    return 0 if all(i.get("ok") for i in res["items"]) else 1


if __name__ == "__main__":
    sys.exit(main())
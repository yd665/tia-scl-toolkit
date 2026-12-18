# -*- coding: utf-8 -*-
"""Unit tests for the online layer: watch XML, S7 framing, and safety gates.

Run:  python tests/online_unit_test.py
Mock S7 server exercises the real client bytes locally; no PLC required.
Openness round-trip against a real V19 project is recorded separately in
the audit report (needs TIA Portal installed).
"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))

import plc_s7  # noqa: E402
import plc_watch_xml as wxml  # noqa: E402

PY = sys.executable
ONLINE = str(SCRIPTS / "plc_online.py")


class MockS7:
    """Minimal S7 server: COTP CC, setup, read var, write var. DB/M only."""

    def __init__(self):
        self.dbs: dict[int, bytearray] = {}
        self.mem = bytearray(256)
        self.mem_q = bytearray(256)
        self.drop_writes = False
        self.fail_writes = False
        self.requests = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)

    def db(self, n: int, size: int = 256) -> bytearray:
        if n not in self.dbs:
            self.dbs[n] = bytearray(size)
        return self.dbs[n]

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle, args=(conn,), daemon=True)
            t.start()

    @staticmethod
    def _recv_exact(c, n):
        buf = b""
        while len(buf) < n:
            chunk = c.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return buf

    def _recv_tpkt(self, c):
        h = self._recv_exact(c, 4)
        if not h:
            return None
        ln = int.from_bytes(h[2:4], "big")
        body = self._recv_exact(c, ln - 4)
        return h + body if body is not None else None

    @staticmethod
    def _tpkt(payload: bytes) -> bytes:
        return b"\x03\x00" + (len(payload) + 4).to_bytes(2, "big") + payload

    def _handle(self, c):
        c.settimeout(5)
        try:
            while not self._stop.is_set():
                frame = self._recv_tpkt(c)
                if frame is None:
                    break
                payload = frame[4:]
                if len(payload) >= 2 and payload[1] == 0xE0:  # COTP CR
                    cc = bytes([0x11, 0xD0, 0x00, 0x01, 0x00, 0x01, 0x00,
                                0xC0, 0x01, 0x0A, 0xC1, 0x02, 0x01, 0x00,
                                0xC2, 0x02, 0x01, 0x01])
                    c.sendall(self._tpkt(cc))
                    continue
                if payload[:3] != b"\x02\xf0\x80" or len(payload) < 3 + 10:
                    break
                s7 = payload[3:]
                if s7[0] != 0x32:
                    break
                rosctr = s7[1]
                ref = s7[4:6]
                param_len = int.from_bytes(s7[6:8], "big")
                data_len = int.from_bytes(s7[8:10], "big")
                param = s7[10:10 + param_len]
                data = s7[10 + param_len:10 + param_len + data_len]
                if rosctr == 0x01 and param and param[0] == 0xF0:  # setup
                    resp_param = bytes.fromhex("F0 00 00 01 00 01 03 C0")
                    hdr = b"\x32\x03\x00\x00" + ref + len(resp_param).to_bytes(2, "big") + b"\x00\x00\x00\x00"
                    c.sendall(self._tpkt(b"\x02\xf0\x80" + hdr + resp_param))
                    continue
                if param and param[0] == 0x04:  # read var
                    item = param[2:]
                    length = int.from_bytes(item[4:6], "big")
                    db = int.from_bytes(item[6:8], "big")
                    area = item[8]
                    addr = (item[9] << 16) | (item[10] << 8) | item[11]
                    byte = addr >> 3
                    buf = self._area(area, db)
                    raw = bytes(buf[byte:byte + length]) if buf is not None else b""
                    if buf is None or len(raw) < length:
                        d = bytes([0x0A, 0x00, 0x00, 0x00])  # object does not exist
                    else:
                        d = bytes([0xFF, 0x04]) + (len(raw) * 8).to_bytes(2, "big") + raw
                        if len(raw) % 2:
                            d += b"\x00"
                    self.requests.append(("read", area, db, byte, length))
                    self._send_ack(c, ref, b"\x04\x01", d)
                    continue
                if param and param[0] == 0x05:  # write var
                    item = param[2:]
                    length = int.from_bytes(item[4:6], "big")
                    db = int.from_bytes(item[6:8], "big")
                    area = item[8]
                    addr = (item[9] << 16) | (item[10] << 8) | item[11]
                    byte = addr >> 3
                    n = length
                    raw = data[4:4 + n]
                    buf = self._area(area, db, create=True)
                    self.requests.append(("write", area, db, byte, n, raw.hex()))
                    if self.fail_writes:
                        # device rejects the write outright -> client raises before anything is written
                        self._send_ack(c, ref, b"\x05\x01", bytes([0x0A]))
                        continue
                    if buf is not None and not self.drop_writes:
                        buf[byte:byte + n] = raw
                    self._send_ack(c, ref, b"\x05\x01", bytes([0xFF]))
                    continue
                break
        except Exception:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def _area(self, area, db, create=False):
        if area == 0x84:
            if db not in self.dbs:
                if not create:
                    return None
                self.dbs[db] = bytearray(256)
            return self.dbs[db]
        if area == 0x83:
            return self.mem
        if area == 0x82:
            return self.mem_q
        if area == 0x81:
            return bytearray(256)
        return None

    def _send_ack(self, c, ref, param, data):
        hdr = b"\x32\x03\x00\x00" + ref + len(param).to_bytes(2, "big") + \
            len(data).to_bytes(2, "big") + b"\x00\x00"
        c.sendall(self._tpkt(b"\x02\xf0\x80" + hdr + param + data))


class MockClient(plc_s7.S7Client):
    def __init__(self, port, **kw):
        super().__init__("127.0.0.1", port=port, **kw)


class AddressTests(unittest.TestCase):
    def test_parse_forms(self):
        cases = {
            "%DB1.DBX0.3": ("DB", 1, 0, 3, "BOOL", 1),
            "DB1.DBW2": ("DB", 1, 2, 0, "WORD", 2),
            "%DB2.DBD4:REAL": ("DB", 2, 4, 0, "REAL", 4),
            "%DB2.DBW0:INT": ("DB", 2, 0, 0, "INT", 2),
            "%M0.0": ("M", 0, 0, 0, "BOOL", 1),
            "MB10": ("M", 0, 10, 0, "BYTE", 1),
            "%MW4": ("M", 0, 4, 0, "WORD", 2),
            "%I0.0": ("I", 0, 0, 0, "BOOL", 1),
            "%QW2": ("Q", 0, 2, 0, "WORD", 2),
        }
        for text, want in cases.items():
            a = plc_s7.parse_address(text)
            self.assertEqual((a.area, a.db, a.byte, a.bit, a.type_name, a.size), want, text)

    def test_display_format(self):
        a = plc_s7.parse_address("%DB1.DBD0", "Float")
        self.assertEqual(a.type_name, "REAL")
        a = plc_s7.parse_address("%DB1.DBW0", "Signed")
        self.assertEqual(a.type_name, "INT")
        a = plc_s7.parse_address("%DB1.DBW0", "Hex")
        self.assertEqual(a.type_name, "WORD")
        with self.assertRaises(ValueError):
            plc_s7.parse_address("%DB1.DBX0.8")
        with self.assertRaises(ValueError):
            plc_s7.parse_address("%DB1.DBW0:REAL")
        with self.assertRaises(ValueError):
            plc_s7.parse_address("%Q0.0:INT")

    def test_encode_decode(self):
        a = plc_s7.parse_address("%DB1.DBW0:INT")
        self.assertEqual(plc_s7.decode_value(plc_s7.encode_value(-123, a), a), -123)
        a = plc_s7.parse_address("%DB1.DBD0:REAL")
        self.assertAlmostEqual(plc_s7.decode_value(plc_s7.encode_value(12.5, a), a), 12.5, places=5)
        a = plc_s7.parse_address("%DB1.DBX0.5")
        raw = bytes([0b00100000])
        self.assertTrue(plc_s7.decode_value(raw, a))
        self.assertFalse(plc_s7.decode_value(bytes([0b00010000]), a))
        with self.assertRaises(ValueError):
            plc_s7.encode_value(40000, plc_s7.parse_address("%DB1.DBW0:INT"))


class WatchXmlTests(unittest.TestCase):
    SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V19" />
  <SW.WatchAndForceTables.PlcWatchTable ID="0">
    <AttributeList><Name>WT</Name></AttributeList>
    <ObjectList>
      <SW.WatchAndForceTables.PlcWatchTableEntry ID="1" CompositionName="Entries">
        <AttributeList>
          <Address>%M0.0</Address>
          <DisplayFormat>Bool</DisplayFormat>
          <ModifyIntention>true</ModifyIntention>
          <ModifyTrigger>OnceOnlyAtStart</ModifyTrigger>
          <ModifyValue>TRUE</ModifyValue>
        </AttributeList>
      </SW.WatchAndForceTables.PlcWatchTableEntry>
    </ObjectList>
  </SW.WatchAndForceTables.PlcWatchTable>
</Document>"""

    def test_attribute_for_and_quote(self):
        for a in ("%M0.0", "M0.0", "DB1.DBW0", "%DB1.DBX0.0", "IW64", "Q4.7"):
            self.assertEqual(wxml.attribute_for(a), "Address", a)
        for s in ("MCP_Start", '"MCP_Start"', '"DB".Member', "Motor.Run"):
            self.assertEqual(wxml.attribute_for(s), "Name", s)
        self.assertEqual(wxml.quote_symbol("MCP_Start"), '"MCP_Start"')
        self.assertEqual(wxml.quote_symbol("DB.Counter"), '"DB".Counter')
        self.assertEqual(wxml.quote_symbol('"DB".Counter'), '"DB".Counter')
        self.assertTrue(wxml.same_symbol("MCP_Start", '"mcp_start"'))

    def test_rows_and_defaults(self):
        rows = wxml.load_rows(self.SAMPLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].address, "%M0.0")
        self.assertEqual(rows[0].modify_value, "TRUE")
        self.assertEqual(rows[0].modify_trigger, "OnceOnlyAtStart")
        self.assertEqual(rows[0].monitor_trigger, "Permanent")  # omitted = default

    def test_upsert_update_and_strip_readonly(self):
        root = wxml.parse_xml(self.SAMPLE)
        self.assertEqual(wxml.table_name(root), "WT")
        action = wxml.upsert(root, "%M0.0", "FALSE", "Permanent")
        self.assertEqual(action, "updated")
        rows = wxml.load_rows(wxml.to_xml_string(root))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].modify_value, "FALSE")
        self.assertEqual(rows[0].modify_trigger, "Permanent")
        self.assertEqual(rows[0].display_format, "Bool")  # preserved
        self.assertNotIn("ModifyIntention", wxml.to_xml_string(root))
        al = wxml.entries(root)[0].find("AttributeList")
        names = [c.tag for c in list(al)]
        self.assertEqual(names, sorted(names))

    def test_upsert_append_ids_and_symbols(self):
        root = wxml.parse_xml(self.SAMPLE)
        self.assertEqual(wxml.upsert(root, "MCP_Start", "TRUE", "Permanent"), "appended")
        self.assertEqual(wxml.upsert(root, "DB1.DBW2", "123", "OnceOnlyAtStart"), "appended")
        self.assertEqual(wxml.upsert(root, " %db1.dbw2 ", "456", "Permanent"), "updated")
        rows = wxml.load_rows(wxml.to_xml_string(root))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1].name, '"MCP_Start"')
        self.assertEqual(rows[2].address, "DB1.DBW2")
        self.assertEqual(rows[2].modify_value, "456")
        ids = [e.attrib["ID"] for e in wxml.entries(root)]
        self.assertEqual(ids, ["1", "2", "3"])
        self.assertEqual(wxml.next_id(root), "4")
        with self.assertRaises(ValueError):
            wxml.upsert(root, "%M0.0", "TRUE", "BadTrigger")
        with self.assertRaises(ValueError):
            wxml.upsert(root, "%M0.0", "", "Permanent")

    def test_new_table_upsert(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<Document><Engineering version="V19" />
<SW.WatchAndForceTables.PlcWatchTable ID="0"><AttributeList><Name>NewT</Name></AttributeList>
<ObjectList /></SW.WatchAndForceTables.PlcWatchTable></Document>"""
        root = wxml.parse_xml(xml)
        self.assertEqual(wxml.upsert(root, "%DB5.DBD0", "1.5", "OnceOnlyAtStart"), "appended")
        self.assertEqual(wxml.upsert(root, "%db5.dbd0", "2.5", "OnceOnlyAtStart"), "updated")
        rows = wxml.load_rows(wxml.to_xml_string(root))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].modify_value, "2.5")


class S7MockTests(unittest.TestCase):
    def setUp(self):
        self.srv = MockS7()
        self.addCleanup(self.srv.close)
        self.srv.db(2)[0] = 0  # SimMode FALSE
        self.srv.db(3)[0] = 1  # OutInhibited TRUE
        self.srv.db(10)[0:2] = b"\x00\x00"

    def test_read_addresses(self):
        srv = self.srv
        srv.db(1)[0:2] = struct.pack(">h", -2)
        srv.db(1)[2:6] = struct.pack(">f", 12.5)
        srv.db(1)[6] = 0xAB
        srv.mem[0] = 0b00000100
        srv.mem[4:6] = struct.pack(">H", 65000)
        with MockClient(srv.port) as c:
            self.assertTrue(c.read_address(plc_s7.parse_address("%M0.2")))
            self.assertFalse(c.read_address(plc_s7.parse_address("%M0.0")))
            self.assertEqual(c.read_address(plc_s7.parse_address("%DB1.DBW0:INT")), -2)
            self.assertAlmostEqual(c.read_address(plc_s7.parse_address("%DB1.DBD2:REAL")), 12.5, 5)
            self.assertEqual(c.read_address(plc_s7.parse_address("%DB1.DBB6")), 0xAB)
            self.assertEqual(c.read_address(plc_s7.parse_address("%MW4")), 65000)

    def test_write_and_bool(self):
        srv = self.srv
        with MockClient(srv.port) as c:
            a = plc_s7.parse_address("%DB10.DBW0:INT")
            c.write_address(a, 123)
            self.assertEqual(c.read_address(a), 123)
            b = plc_s7.parse_address("%DB10.DBX5.2")
            c.write_address(b, True)
            self.assertTrue(c.read_address(b))
            with self.assertRaises(plc_s7.S7Error):
                c.write_address(plc_s7.parse_address("%Q0.0"), True)
            with self.assertRaises(plc_s7.S7Error):
                c.write_bytes("I", 0, 0, b"\x01")

    def _run_cli(self, *args, **kw):
        p = subprocess.run([PY, ONLINE] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=30, **kw)
        out = p.stdout.decode("utf-8", errors="replace")
        start = out.find("{")
        data = json.loads(out[start:]) if start >= 0 else {}
        return p.returncode, data

    def test_cli_read_only(self):
        self.srv.db(1)[2:6] = struct.pack(">f", 12.5)
        self.srv.mem[0] = 0b00000100
        rc, data = self._run_cli("s7-read", "--ip", "127.0.0.1", "--port", str(self.srv.port),
                                 "--address", "%DB1.DBD2:REAL", "--address", "%M0.2")
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["read_only"])
        vals = {i["address"]: i["value"] for i in data["items"]}
        self.assertAlmostEqual(vals["%DB1.DBD2:REAL"], 12.5, places=5)
        self.assertTrue(vals["%M0.2"])
        # read never writes
        self.assertFalse([r for r in self.srv.requests if r[0] == "write"])

    def test_cli_write_gate_false_blocked(self):
        rc, data = self._run_cli("s7-write", "--ip", "127.0.0.1", "--port", str(self.srv.port),
                                 "--sim-mode-addr", "%DB2.DBX0.0", "--out-inhibited-addr", "%DB3.DBX0.0",
                                 "--set", "%DB10.DBW0:INT=123", "--apply", "--plan-hash", "x")
        self.assertEqual(rc, 4, data)
        self.assertTrue(data.get("blocked"))
        self.assertFalse(data["gate"]["passed"])
        self.assertEqual(self.srv.db(10)[0:2], b"\x00\x00")
        self.assertFalse([r for r in self.srv.requests if r[0] == "write"])

    def test_cli_gates_and_plan_hash(self):
        # open both gates
        self.srv.db(2)[0] = 1
        base = ["s7-write", "--ip", "127.0.0.1", "--port", str(self.srv.port),
                "--sim-mode-addr", "%DB2.DBX0.0", "--out-inhibited-addr", "%DB3.DBX0.0"]
        # dry-run: no write, gives plan hash
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=123"]))
        self.assertEqual(rc, 0, d)
        self.assertTrue(d["dry_run"])
        self.assertFalse(d["applied"])
        self.assertEqual(self.srv.db(10)[0:2], b"\x00\x00")
        ph = d["plan_hash"]

        # wrong hash -> refused
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=123",
                                        "--apply", "--plan-hash", "deadbeef"]))
        self.assertEqual(rc, 3, d)
        self.assertEqual(self.srv.db(10)[0:2], b"\x00\x00")

        # adding a second target changes the plan hash -> refused
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=123", "--set", "%DB10.DBB3=7",
                                        "--apply", "--plan-hash", ph]))
        self.assertEqual(rc, 3, d)

        # apply correct hash -> writes and verifies readback
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=123",
                                        "--apply", "--plan-hash", ph]))
        self.assertEqual(rc, 0, d)
        self.assertTrue(d["ok"])
        self.assertEqual(self.srv.db(10)[0:2], struct.pack(">h", 123))
        self.assertTrue(d["written"][0]["matches"])
        self.assertFalse(d["force_used"])

        # cannot target a gate DB
        rc, d = self._run_cli(*(base + ["--set", "%DB2.DBB1=1"]))
        self.assertEqual(rc, 2, d)
        self.assertIn("gate DB", d.get("error", ""))

        # Q target refused at parse stage
        rc, d = self._run_cli(*(base + ["--set", "%Q0.0=TRUE"]))
        self.assertEqual(rc, 2, d)
        self.assertIn("DB address", d.get("error", ""))

        # M target refused at parse stage
        rc, d = self._run_cli(*(base + ["--set", "%MW0=1"]))
        self.assertEqual(rc, 2, d)
        self.assertIn("DB address", d.get("error", ""))

        # write dropped by device -> readback mismatch + rollback attempt
        self.srv.drop_writes = True
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=55"]))
        self.assertEqual(rc, 0, d)
        ph2 = d["plan_hash"]
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=55",
                                        "--apply", "--plan-hash", ph2]))
        self.assertEqual(rc, 1, d)
        self.assertFalse(d["ok"])
        self.assertTrue(d["rolled_back"])
        self.assertEqual(d["rollback_targets"], 1)
        self.assertIsNotNone(d["rollback_verified"])

    def test_cli_bool_literal_rejected(self):
        """非法 BOOL 字面量必须报错，且一个字节都不写（旧的静默强转会把 garbage 写成 FALSE）。"""
        self.srv.db(2)[0] = 1
        base = ["s7-write", "--ip", "127.0.0.1", "--port", str(self.srv.port),
                "--sim-mode-addr", "%DB2.DBX0.0", "--out-inhibited-addr", "%DB3.DBX0.0"]
        for bad in ("garbage", "maybe", "2", "T", "truee"):
            rc, d = self._run_cli(*(base + ["--set", f"%DB10.DBX0.0={bad}"]))
            self.assertEqual(rc, 2, (bad, d))
            self.assertIn("BOOL", d.get("error", ""))
        self.assertFalse([r for r in self.srv.requests if r[0] == "write"])
        # 白名单字面量照常可用（预演不写）
        for good in ("TRUE", "false", "On", "off", "1", "0", "YES", "no"):
            rc, d = self._run_cli(*(base + ["--set", f"%DB10.DBX0.0={good}"]))
            self.assertEqual(rc, 0, (good, d))
            self.assertTrue(d.get("dry_run"))
        self.assertFalse([r for r in self.srv.requests if r[0] == "write"])

    def test_cli_rollback_not_reported_when_nothing_written(self):
        """第一个写请求就被设备拒绝时没有可回滚的东西，rolled_back 必须是 false。"""
        self.srv.db(2)[0] = 1
        base = ["s7-write", "--ip", "127.0.0.1", "--port", str(self.srv.port),
                "--sim-mode-addr", "%DB2.DBX0.0", "--out-inhibited-addr", "%DB3.DBX0.0"]
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=77"]))
        self.assertEqual(rc, 0, d)
        ph = d["plan_hash"]
        self.srv.fail_writes = True
        rc, d = self._run_cli(*(base + ["--set", "%DB10.DBW0:INT=77",
                                        "--apply", "--plan-hash", ph]))
        self.assertEqual(rc, 1, d)
        self.assertFalse(d["ok"])
        self.assertFalse(d["rolled_back"])
        self.assertEqual(d["rollback_targets"], 0)
        self.assertIsNone(d["rollback_verified"])
        self.assertEqual(d["written"], [])
        self.assertEqual(self.srv.db(10)[0:2], b"\x00\x00")

    def test_invalid_target_size_refused(self):
        rc, d = self._run_cli_simple()
        self.assertEqual(rc, 2)
        self.assertIn("out of range", d.get("error", ""))

    def _run_cli_simple(self):
        p = subprocess.run([PY, ONLINE, "s7-write", "--ip", "127.0.0.1",
                            "--sim-mode-addr", "%DB2.DBX0.0", "--out-inhibited-addr", "%DB3.DBX0.0",
                            "--set", "%DB10.DBW0:INT=99999"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = p.stdout.decode("utf-8", errors="replace")
        return p.returncode, json.loads(out)


class TiaVersionTests(unittest.TestCase):
    def test_normalize_and_resolve(self):
        import _tiaver
        self.assertEqual(_tiaver.normalize_version("V19"), 19)
        self.assertEqual(_tiaver.normalize_version("19"), 19)
        self.assertEqual(_tiaver.normalize_version("v19.1"), 19)
        for bad in ("V9", "abc", "V19 SP1", ""):
            with self.assertRaises(ValueError):
                _tiaver.normalize_version(bad)
        self.assertEqual(_tiaver.resolve_engineering_version("V16"), 16)
        detected = _tiaver.detect_portal_version()
        self.assertTrue(detected is None or isinstance(detected, int))

    def test_no_silent_default(self):
        import _tiaver
        saved_bases = _tiaver.BASES
        saved_env = os.environ.pop("TIA_OPENNESS_ROOT", None)
        try:
            _tiaver.BASES = ()
            with self.assertRaises(RuntimeError):
                _tiaver.resolve_engineering_version("")
        finally:
            _tiaver.BASES = saved_bases
            if saved_env is not None:
                os.environ["TIA_OPENNESS_ROOT"] = saved_env


class WatchSetGuardTests(unittest.TestCase):
    def _run(self, *args):
        p = subprocess.run([PY, ONLINE] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=60)
        out = p.stdout.decode("utf-8", errors="replace")
        start = out.find("{")
        return p.returncode, (json.loads(out[start:]) if start >= 0 else {})

    def test_output_area_refused_before_any_openness_call(self):
        """%Q 必须在碰工程之前就被拒（护栏在 _export_table 之前），不产生任何 Openness 调用。"""
        rc, d = self._run("watch-set", "--project", "nonexistent.ap19", "--table", "TK",
                          "--address", "%Q0.0", "--value", "TRUE")
        self.assertEqual(rc, 2, d)
        self.assertEqual(d.get("stage"), "area-guard")
        self.assertFalse(d.get("applied"))
        self.assertIn("输出映像", d.get("error", ""))
        self.assertIn("--allow-output-area", d.get("error", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
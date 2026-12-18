# -*- coding: utf-8 -*-
"""Online layer for tia-scl-toolkit (TIA Portal V19 Openness + pure S7).

Subcommands:
  state / routes / connect / disconnect    Openness OnlineProvider probes
  watch-list / watch-rows / watch-export   read watch-table configuration
  watch-monitor                            read absolute watch rows over S7 (read-only)
  watch-set                                XML round trip ModifyValue + readback (no force)
  s7-read                                  direct absolute-address S7 read (read-only)
  s7-write                                 gated write of internal DB variables
  force-list / force-export                offline force-table listing/export ONLY

Safety contract for s7-write:
  * Before any write, read SimMode gate and OutInhibited gate (both BOOL, DB area).
    Both MUST be TRUE; otherwise refuse without writing.
  * Target must be an absolute DB address (%DBn....); %Q / %I / %M targets are refused.
  * Targets in either gate DB are refused (you cannot disable the safety gate by writing it).
  * BOOL values accept only TRUE/FALSE/1/0/ON/OFF/YES/NO; anything else is an error
    (never silently coerced to FALSE).
  * Dry-run by default; --apply requires the exact --plan-hash from the dry-run.
  * Read-back verifies every written value; mismatch triggers best-effort restore, and the
    restore itself is read back (rollback_verified). rolled_back is true only when something
    was actually written back.
  * No force table is ever activated.

watch-set is a different write path and is NOT covered by the SimMode/OutInhibited gate:
it edits the project's watch-table ModifyValue through Openness and never talks to the CPU,
but TIA will apply that value once it is online with modify enabled. Therefore:
  * %Q (process image output) is refused unless --allow-output-area is given;
  * %I / %M / symbol rows are allowed but reported with an explicit warning;
  * the result always carries write_path.gate = "none" so this is visible in the record.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import plc_s7  # noqa: E402
import plc_watch_xml as wxml  # noqa: E402
import _tiaver  # noqa: E402

OPENNESS_PS1 = HERE / "online_openness.ps1"

# BOOL 字面量白名单：不在表里的写法一律报错，不做静默强转。
BOOL_TRUE_LITERALS = {"TRUE", "1", "ON", "YES"}
BOOL_FALSE_LITERALS = {"FALSE", "0", "OFF", "NO"}


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "mbcs"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def run_openness(action: str, project: str, plc: str = "", extra: list[str] | None = None,
                 timeout: float = 180.0) -> dict:
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OPENNESS_PS1),
           "-Action", action, "-Project", str(project)]
    if plc:
        cmd += ["-Plc", plc]
    if extra:
        cmd += extra
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    out = _decode(p.stdout or b"")
    err = _decode(p.stderr or b"")
    obj = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
                break
            except Exception:
                continue
    if obj is None:
        obj = {"ok": False, "action": action, "error": (err or out).strip()[:2000],
               "exitCode": p.returncode}
    obj.setdefault("exitCode", p.returncode)
    return obj


def plan_hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _tmp_xml(prefix: str) -> str:
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".xml")
    os.close(fd)
    return path


def _export_table(project: str, table: str, plc: str = "") -> dict:
    path = _tmp_xml("tiascl_watch_")
    try:
        os.remove(path)
    except OSError:
        pass
    res = run_openness("watch-export", project, plc, ["-TableName", table, "-OutFile", path])
    res["_xml_path"] = path
    return res


def _new_table_xml(table: str, version: int) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Document>\n'
        f'  <Engineering version="V{int(version)}" />\n'
        '  <SW.WatchAndForceTables.PlcWatchTable ID="0">\n'
        f'    <AttributeList>\n      <Name>{table}</Name>\n    </AttributeList>\n'
        '    <ObjectList />\n'
        '  </SW.WatchAndForceTables.PlcWatchTable>\n'
        '</Document>\n'
    )


def _area_of(address: str):
    """绝对地址返回区域（DB/M/I/Q），符号行返回 None。"""
    try:
        return plc_s7.parse_address(address).area
    except Exception:
        return None


# ---------------------------------------------------------------- state/routes

def cmd_openness_simple(args, action):
    extra = []
    if action == "connect":
        for key, flag in (("pc_interface", "-PcInterface"), ("target_interface", "-TargetInterface"),
                          ("target_address", "-TargetAddress"), ("timeout", "-TimeoutSec")):
            v = getattr(args, key, None)
            if v not in (None, ""):
                extra += [flag, str(v)]
    res = run_openness(action, args.project, getattr(args, "plc", "") or "", extra,
                       timeout=(getattr(args, "timeout", 30) or 30) + 120)
    _print(res)
    return 0 if res.get("ok") else 1


def cmd_watch_list(args):
    res = run_openness("watch-list", args.project, args.plc or "")
    _print(res)
    return 0 if res.get("ok") else 1


def cmd_watch_rows(args):
    res = _export_table(args.project, args.table, args.plc or "")
    if not res.get("ok"):
        _print(res)
        return 1
    try:
        rows = [r.to_dict() for r in wxml.load_rows(res["_xml_path"])]
    finally:
        try:
            os.remove(res["_xml_path"])
        except OSError:
            pass
    _print({"ok": True, "table": args.table, "rows": rows, "count": len(rows)})
    return 0


def cmd_watch_export(args):
    res = run_openness("watch-export", args.project, args.plc or "",
                       ["-TableName", args.table, "-OutFile", args.out_file])
    _print(res)
    return 0 if res.get("ok") else 1


def cmd_force_list(args):
    res = run_openness("force-list", args.project, args.plc or "")
    _print(res)
    return 0 if res.get("ok") else 1


def cmd_force_export(args):
    res = run_openness("force-export", args.project, args.plc or "",
                       ["-TableName", args.table, "-OutFile", args.out_file])
    _print(res)
    return 0 if res.get("ok") else 1


# ---------------------------------------------------------------- watch-monitor

def cmd_watch_monitor(args):
    exp = _export_table(args.project, args.table, args.plc or "")
    if not exp.get("ok"):
        _print(exp)
        return 1
    try:
        rows = wxml.load_rows(exp["_xml_path"])
    finally:
        try:
            os.remove(exp["_xml_path"])
        except OSError:
            pass
    items = []
    for r in rows:
        addr = (r.address or "").strip()
        if not addr and r.name:
            items.append({"address": r.name, "ok": False, "unresolved": True,
                          "reason": "symbol row has no absolute address; S7 read needs %DBn... absolute address"})
            continue
        if addr and not addr.startswith("%"):
            addr = "%" + addr
        try:
            parsed = plc_s7.parse_address(addr, r.display_format or None)
            items.append({"address": addr, "ok": None, "type": parsed.type_name,
                          "display_format": r.display_format})
        except Exception as ex:
            items.append({"address": addr or r.name, "ok": False, "unresolved": True, "reason": str(ex)})

    readable = [it for it in items if it.get("ok") is None]
    snapshots = []
    stats = {}
    count = max(1, int(args.count))
    interval = max(0.0, float(args.interval))
    client = None
    try:
        if readable:
            client = plc_s7.S7Client(args.ip, rack=args.rack, slot=args.slot, timeout=args.timeout)
            client.connect()
        for i in range(count):
            snap = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "items": []}
            for it in items:
                if it.get("ok") is False:
                    snap["items"].append(dict(it))
                    continue
                try:
                    addr = plc_s7.parse_address(it["address"], it.get("display_format") or None)
                    val = client.read_address(addr)
                    snap["items"].append({"address": it["address"], "ok": True,
                                          "type": it["type"], "value": val})
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        st = stats.setdefault(it["address"], {"samples": 0, "min": val, "max": val,
                                                              "sum": 0.0})
                        st["samples"] += 1
                        st["min"] = min(st["min"], val)
                        st["max"] = max(st["max"], val)
                        st["sum"] += float(val)
                except Exception as ex:
                    snap["items"].append({"address": it["address"], "ok": False, "error": str(ex)})
            snapshots.append(snap)
            if i + 1 < count and interval > 0:
                time.sleep(interval)
    except Exception as ex:
        _print({"ok": False, "stage": "s7-connect", "error": str(ex), "table": args.table,
                "items": items})
        return 2
    finally:
        if client:
            client.close()
    summary = {}
    for a, st in stats.items():
        summary[a] = {"samples": st["samples"], "min": st["min"], "max": st["max"],
                      "avg": round(st["sum"] / st["samples"], 6)}
    latest = snapshots[-1] if snapshots else {"items": []}
    ok = all(it.get("ok") is not False for it in latest["items"])
    _print({"ok": ok, "table": args.table, "ip": args.ip, "rack": args.rack, "slot": args.slot,
            "count": count, "latest": latest, "samples": snapshots if count > 1 else None,
            "stats": summary if count > 1 else None})
    return 0 if ok else 1


# ---------------------------------------------------------------- watch-set

TRIGGERS = sorted(wxml.TRIGGERS)


def _watch_xml_address(address: str) -> str:
    """TIA watch-table Address must not carry our CLI :TYPE suffix."""
    a = address.strip()
    if a.startswith("%") and ":" in a:
        base, suffix = a.rsplit(":", 1)
        if suffix.strip().upper() in plc_s7.TYPE_INFO:
            return base
    return a


def cmd_watch_set(args):
    if args.trigger not in wxml.TRIGGERS:
        _print({"ok": False, "error": f"unsupported trigger {args.trigger}; use one of {TRIGGERS}"})
        return 2
    watch_addr = _watch_xml_address(args.address)
    if watch_addr != args.address.strip():
        try:
            plc_s7.parse_address(args.address)
        except Exception as ex:
            _print({"ok": False, "stage": "parse-address", "error": str(ex)})
            return 2
    args = argparse.Namespace(**vars(args))
    args.address = watch_addr

    # 区域护栏：watch-set 不经过 s7-write 的 SimMode/OutInhibited 双门禁（它走 Openness 写工程配置，
    # 根本不连 CPU），所以只能靠区域限制把最危险的目标挡在门外。
    area = _area_of(args.address)
    if area == "Q" and not args.allow_output_area:
        _print({"ok": False, "applied": False, "stage": "area-guard", "address": args.address,
                "area": area,
                "error": "拒绝给输出映像 %Q 配 ModifyValue：TIA 在线启用修改时会直接改写过程映像输出，"
                         "可能驱动现场执行器，而这条路径没有 SimMode/OutInhibited 双门禁。"
                         "确认后果后加 --allow-output-area；或改用 s7-write（受双门禁保护）。"})
        return 2
    area_warnings = []
    if area == "Q":
        area_warnings.append("目标在 %Q 输出映像：已用 --allow-output-area 放行，本路径无双门禁保护")
    elif area in ("I", "M"):
        area_warnings.append(f"目标在 %{area} 区：本路径没有 SimMode/OutInhibited 双门禁，"
                             "ModifyValue 是否生效取决于 TIA 是否在线并启用修改")
    elif area is None:
        area_warnings.append("符号行：无法从地址判断区域，本路径没有 SimMode/OutInhibited 双门禁")
    write_path = {
        "kind": "watch-table-config",
        "gate": "none",
        "note": "只写监控表 ModifyValue/ModifyTrigger 配置，不激活强制表、不直接写 CPU；"
                "但 TIA 在线并启用修改时 ModifyValue 会改写 PLC，这条路径不受 s7-write 双门禁保护。",
    }

    exp = _export_table(args.project, args.table, args.plc or "")
    created_new = False
    tmp_path = None
    if exp.get("ok"):
        tmp_path = exp["_xml_path"]
        with open(tmp_path, "r", encoding="utf-8-sig") as f:
            xml_text = f.read()
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    else:
        err_l = (exp.get("error") or "").lower()
        if "not found" not in err_l:
            _print(exp)
            return 1
        created_new = True
        try:
            eng_ver = _tiaver.resolve_engineering_version(args.version)
        except (ValueError, RuntimeError) as ex:
            _print({"ok": False, "applied": False, "stage": "version", "error": str(ex),
                    "hint": "新建监控表需要写 <Engineering version>，不能写死；"
                            "探测不到本机 Portal 时请显式传 --version Vxx"})
            return 2
        xml_text = _new_table_xml(args.table, eng_ver)

    root = wxml.parse_xml(xml_text)
    old_row = None
    for r in wxml.load_rows(xml_text.encode("utf-8")):
        kind = wxml.attribute_for(args.address)
        old_val = r.address if kind == "Address" else r.name
        match = (wxml.norm_address(old_val) == wxml.norm_address(args.address)) if kind == "Address" \
            else wxml.same_symbol(old_val, args.address)
        if match:
            old_row = r.to_dict()
            break
    action = wxml.upsert(root, args.address, args.value, args.trigger)
    new_xml = wxml.to_xml_string(root)
    plan = {
        "action": "watch-set", "project": str(Path(args.project).resolve()),
        "plc": args.plc or "", "table": args.table, "address": args.address,
        "modify_value": args.value, "modify_trigger": args.trigger,
        "row_action": action, "table_created": created_new,
        "old_row": old_row, "save": bool(args.save),
        "area": area, "allow_output_area": bool(args.allow_output_area),
        "force_used": False,
    }
    ph = plan_hash({k: plan[k] for k in ("project", "plc", "table", "address", "modify_value",
                                         "modify_trigger", "row_action", "save", "area",
                                         "allow_output_area")})
    if not args.apply:
        _print({"ok": True, "applied": False, "plan_hash": ph, "plan": plan,
                "write_path": write_path, "warnings": area_warnings,
                "note": "dry-run only. Re-run with --apply --plan-hash <hash> to import into the project."})
        return 0
    if not args.plan_hash or args.plan_hash.strip() != ph:
        _print({"ok": False, "applied": False, "error": "plan hash mismatch; run dry-run first",
                "expected_plan_hash": ph, "plan": plan})
        return 3

    fd, tmp_xml = tempfile.mkstemp(prefix="tiascl_watch_set_", suffix=".xml")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(new_xml)
    try:
        extra = ["-XmlFile", tmp_xml]
        if args.save:
            extra += ["-Save"]
        imp = run_openness("watch-import", args.project, args.plc or "", extra)
    finally:
        try:
            os.remove(tmp_xml)
        except OSError:
            pass
    if not imp.get("ok"):
        _print({"ok": False, "applied": False, "plan_hash": ph, "import": imp})
        return 1

    # readback via fresh export
    rb = _export_table(args.project, args.table, args.plc or "")
    if not rb.get("ok"):
        _print({"ok": False, "applied": True, "plan_hash": ph, "import": imp,
                "readback": rb, "error": "import reported ok but readback export failed"})
        return 1
    try:
        rows = wxml.load_rows(rb["_xml_path"])
    finally:
        try:
            os.remove(rb["_xml_path"])
        except OSError:
            pass
    want_addr = args.address.strip()
    kind = wxml.attribute_for(want_addr)
    hit = None
    for r in rows:
        val = r.address if kind == "Address" else r.name
        if kind == "Address" and wxml.norm_address(val) == wxml.norm_address(want_addr):
            hit = r
            break
        if kind == "Name" and wxml.same_symbol(val, want_addr):
            hit = r
            break
    readback_ok = bool(hit and hit.modify_value == args.value and hit.modify_trigger == args.trigger
                       and (hit.address or hit.name))
    res = {
        "ok": readback_ok, "applied": True, "plan_hash": ph, "import": imp,
        "readback": {"row": hit.to_dict() if hit else None, "matches": readback_ok},
        "plan": plan, "force_used": False,
        "write_path": write_path, "warnings": area_warnings,
        "note": ("Watch-table configuration only. ModifyValue execution still depends on TIA Portal "
                 "being online with monitoring/modify active; this tool never force-writes a CPU."),
    }
    _print(res)
    return 0 if readback_ok else 1


# ---------------------------------------------------------------- s7-read

def cmd_s7_read(args):
    formats = {}
    for spec in args.display_format or []:
        if "=" not in spec:
            _print({"ok": False, "error": "display-format must be ADDRESS=FORMAT"})
            return 2
        a, f = spec.split("=", 1)
        formats[a.strip()] = f.strip()
    try:
        res = plc_s7.read_items(args.ip, args.address, args.rack, args.slot, args.timeout, formats,
                                port=args.port)
    except Exception as ex:
        _print({"ok": False, "error": str(ex)})
        return 2
    ok = all(i.get("ok") for i in res["items"])
    res["ok"] = ok
    res["port"] = args.port
    res["read_only"] = True
    _print(res)
    return 0 if ok else 1


# ---------------------------------------------------------------- s7-write

def _parse_set_specs(specs: list[str]) -> list[tuple[plc_s7.S7Address, object, str]]:
    out = []
    for s in specs:
        if "=" not in s:
            raise ValueError(f"set spec must be ADDRESS=VALUE: {s}")
        a, v = s.split("=", 1)
        addr = plc_s7.parse_address(a)
        # safety area checks: only DB targets; %Q/%I/%M refused
        if addr.area != "DB":
            raise ValueError(f"write refused: target must be a DB address, got {a} (area {addr.area})")
        if addr.type_name == "BOOL":
            # 白名单：非法字面量必须报错。旧实现把任意字符串静默当成 FALSE，
            # `--set %DB101.DBX0.0=garbage` 会直接写 0 且不报任何错。
            lit = v.strip().upper()
            if lit in BOOL_TRUE_LITERALS:
                vv = True
            elif lit in BOOL_FALSE_LITERALS:
                vv = False
            else:
                raise ValueError(
                    f"BOOL 值不合法：{s!r}；只接受 "
                    f"{'/'.join(sorted(BOOL_TRUE_LITERALS))} 或 {'/'.join(sorted(BOOL_FALSE_LITERALS))}"
                )
        elif addr.type_name == "REAL":
            vv = float(v)
        else:
            vv = int(v, 0)
        # validate range/encoding now (raises before connecting)
        plc_s7.encode_value(vv, addr)
        out.append((addr, vv, s))
    if not out:
        raise ValueError("at least one --set ADDRESS=VALUE is required")
    return out


def cmd_s7_write(args):
    try:
        targets = _parse_set_specs(args.set or [])
        gate_sim = plc_s7.parse_address(args.sim_mode_addr, "Bool")
        gate_out = plc_s7.parse_address(args.out_inhibited_addr, "Bool")
        for g, nm in ((gate_sim, "sim_mode_addr"), (gate_out, "out_inhibited_addr")):
            if g.area != "DB" or g.type_name != "BOOL":
                raise ValueError(f"{nm} must be a DB BOOL bit address (e.g. %DB2.DBX0.0)")
        gate_dbs = {gate_sim.db, gate_out.db}
        for addr, _v, raw in targets:
            if addr.db in gate_dbs:
                raise ValueError(f"write refused: {raw} is inside a gate DB ({sorted(gate_dbs)}); "
                                 "cannot modify safety gate variables")
            if (addr.area, addr.db, addr.byte, addr.bit) in {
                (g.area, g.db, g.byte, g.bit) for g in (gate_sim, gate_out)
            }:
                raise ValueError(f"write refused: {raw} equals a gate address")
    except Exception as ex:
        _print({"ok": False, "stage": "parse", "error": str(ex)})
        return 2

    gate_info = {"sim_mode": {"address": gate_sim.raw, "db": gate_sim.db},
                 "out_inhibited": {"address": gate_out.raw, "db": gate_out.db}}
    base_plan = {
        "action": "s7-write", "ip": args.ip, "port": args.port, "rack": args.rack, "slot": args.slot,
        "sim_mode_addr": gate_sim.raw, "out_inhibited_addr": gate_out.raw,
        "targets": [{"address": a.raw, "value": v, "type": a.type_name} for a, v, _ in targets],
    }
    ph = plan_hash(base_plan)
    client = plc_s7.S7Client(args.ip, port=args.port, rack=args.rack, slot=args.slot, timeout=args.timeout)
    try:
        client.connect()
        sim = client.read_address(gate_sim)
        out = client.read_address(gate_out)
    except Exception as ex:
        _print({"ok": False, "stage": "connect-or-gate-read", "error": str(ex), "plan": base_plan})
        return 2
    gate_ok = bool(sim) and bool(out)
    gate_info["sim_mode"]["value"] = bool(sim)
    gate_info["out_inhibited"]["value"] = bool(out)
    gate_info["passed"] = gate_ok

    old_values = []
    for addr, _v, _raw in targets:
        try:
            old_values.append({"address": addr.raw, "value": client.read_address(addr)})
        except Exception as ex:
            client.close()
            _print({"ok": False, "stage": "read-old", "error": str(ex), "gate": gate_info})
            return 2
    plan = dict(base_plan)
    plan["old_values"] = old_values
    plan["gate_passed"] = gate_ok

    if not gate_ok:
        client.close()
        _print({"ok": False, "applied": False, "blocked": True, "plan_hash": ph,
                "gate": gate_info, "plan": plan,
                "error": "SimMode and OutInhibited must both be TRUE before writing; refused."})
        return 4

    if not args.apply:
        client.close()
        _print({"ok": True, "applied": False, "dry_run": True, "plan_hash": ph,
                "gate": gate_info, "plan": plan,
                "note": "dry-run only. Re-run with --apply --plan-hash <hash> to write internal DB variables."})
        return 0
    if not args.plan_hash or args.plan_hash.strip() != ph:
        client.close()
        _print({"ok": False, "applied": False, "blocked": True, "plan_hash": ph,
                "gate": gate_info, "error": "plan hash mismatch; run dry-run first"})
        return 3

    written = []
    failed_at = None
    err_msg = ""
    try:
        for addr, v, _raw in targets:
            client.write_address(addr, v)
            written.append({"address": addr.raw, "value_requested": v})
        # readback
        for w, (addr, v, _raw) in zip(written, targets):
            got = client.read_address(addr)
            w["value_readback"] = got
            if isinstance(v, float):
                w["matches"] = abs(float(got) - v) < 1e-5
            else:
                w["matches"] = (got == v)
            if not w["matches"] and failed_at is None:
                failed_at = addr.raw
    except Exception as ex:
        failed_at = failed_at or "__exception__"
        err_msg = str(ex)

    rolled_back = False
    rollback_verified = None
    rollback_targets = 0
    if failed_at is not None:
        if written:
            try:
                old_map = {o["address"]: o["value"] for o in old_values}
                for w in reversed(written):
                    a = plc_s7.parse_address(w["address"])
                    client.write_address(a, old_map[w["address"]])
                    rollback_targets += 1
                rolled_back = True
                # 回滚也要回读验证，否则「rolled_back=true」只是「发过回写请求」，不是「已恢复」
                restored = True
                for w in reversed(written):
                    a = plc_s7.parse_address(w["address"])
                    got = client.read_address(a)
                    want = old_map[w["address"]]
                    same = (abs(float(got) - float(want)) < 1e-5
                            if isinstance(want, float) else got == want)
                    if not same:
                        restored = False
                rollback_verified = restored
            except Exception as rex:
                err_msg += f" | rollback failed: {rex}"
                rollback_verified = False
        else:
            # 一个字节都没写出去，没有可回滚的东西；不能报 rolled_back=true 误导排障
            err_msg += " | nothing was written, no rollback performed"
    client.close()
    ok = failed_at is None and all(w.get("matches") for w in written)
    _print({"ok": ok, "applied": True, "plan_hash": ph, "gate": gate_info,
            "written": written, "rolled_back": rolled_back,
            "rollback_targets": rollback_targets, "rollback_verified": rollback_verified,
            "error": err_msg or None,
            "forbidden_areas": ["%Q", "%I", "%M"], "force_used": False,
            "gate_dbs_blocked": sorted(gate_dbs)})
    return 0 if ok else 1


# ---------------------------------------------------------------- parser

def build_parser():
    p = argparse.ArgumentParser(description="TIA Portal online / watch / S7 toolkit")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name in ("state", "routes", "disconnect"):
        sp = sub.add_parser(name)
        sp.add_argument("--project", required=True)
        sp.add_argument("--plc", default="")
    sp = sub.add_parser("connect")
    sp.add_argument("--project", required=True)
    sp.add_argument("--plc", default="")
    sp.add_argument("--pc-interface", default="")
    sp.add_argument("--target-interface", default="")
    sp.add_argument("--target-address", default="")
    sp.add_argument("--timeout", type=int, default=30)

    sp = sub.add_parser("watch-list")
    sp.add_argument("--project", required=True)
    sp.add_argument("--plc", default="")

    sp = sub.add_parser("watch-rows")
    sp.add_argument("--project", required=True)
    sp.add_argument("--table", required=True)
    sp.add_argument("--plc", default="")

    sp = sub.add_parser("watch-export")
    sp.add_argument("--project", required=True)
    sp.add_argument("--table", required=True)
    sp.add_argument("--out-file", required=True)
    sp.add_argument("--plc", default="")

    sp = sub.add_parser("watch-monitor")
    sp.add_argument("--project", required=True)
    sp.add_argument("--table", required=True)
    sp.add_argument("--plc", default="")
    sp.add_argument("--ip", required=True)
    sp.add_argument("--rack", type=int, default=0)
    sp.add_argument("--slot", type=int, default=1)
    sp.add_argument("--timeout", type=float, default=5.0)
    sp.add_argument("--interval", type=float, default=1.0)
    sp.add_argument("--count", type=int, default=1)

    sp = sub.add_parser("watch-set")
    sp.add_argument("--project", required=True)
    sp.add_argument("--plc", default="")
    sp.add_argument("--table", required=True)
    sp.add_argument("--address", required=True)
    sp.add_argument("--value", required=True)
    sp.add_argument("--trigger", default="OnceOnlyAtStart")
    sp.add_argument("--version", default="",
                    help="新建监控表时写的 <Engineering version>（如 V19）；缺省从本机 Portal 探测")
    sp.add_argument("--allow-output-area", action="store_true",
                    help="放行给 %Q 输出映像配 ModifyValue（默认拒绝；这条路径没有 s7-write 双门禁）")
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--plan-hash", default="")
    sp.add_argument("--save", action="store_true")

    sp = sub.add_parser("force-list")
    sp.add_argument("--project", required=True)
    sp.add_argument("--plc", default="")

    sp = sub.add_parser("force-export")
    sp.add_argument("--project", required=True)
    sp.add_argument("--table", required=True)
    sp.add_argument("--out-file", required=True)
    sp.add_argument("--plc", default="")

    sp = sub.add_parser("s7-read")
    sp.add_argument("--ip", required=True)
    sp.add_argument("--port", type=int, default=102)
    sp.add_argument("--rack", type=int, default=0)
    sp.add_argument("--slot", type=int, default=1)
    sp.add_argument("--timeout", type=float, default=5.0)
    sp.add_argument("--address", action="append", required=True)
    sp.add_argument("--display-format", action="append", default=[])

    sp = sub.add_parser("s7-write")
    sp.add_argument("--ip", required=True)
    sp.add_argument("--port", type=int, default=102)
    sp.add_argument("--rack", type=int, default=0)
    sp.add_argument("--slot", type=int, default=1)
    sp.add_argument("--timeout", type=float, default=5.0)
    sp.add_argument("--sim-mode-addr", required=True)
    sp.add_argument("--out-inhibited-addr", required=True)
    sp.add_argument("--set", action="append", required=True, metavar="ADDR=VALUE")
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--plan-hash", default="")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    handlers = {
        "state": lambda a: cmd_openness_simple(a, "state"),
        "routes": lambda a: cmd_openness_simple(a, "routes"),
        "connect": lambda a: cmd_openness_simple(a, "connect"),
        "disconnect": lambda a: cmd_openness_simple(a, "disconnect"),
        "watch-list": cmd_watch_list,
        "watch-rows": cmd_watch_rows,
        "watch-export": cmd_watch_export,
        "watch-monitor": cmd_watch_monitor,
        "watch-set": cmd_watch_set,
        "force-list": cmd_force_list,
        "force-export": cmd_force_export,
        "s7-read": cmd_s7_read,
        "s7-write": cmd_s7_write,
    }
    try:
        return handlers[args.cmd](args)
    except Exception as ex:
        _print({"ok": False, "error": str(ex), "command": args.cmd})
        return 1


if __name__ == "__main__":
    sys.exit(main())
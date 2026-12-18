# -*- coding: utf-8 -*-
"""Pure-Python SimaticML watch-table XML helpers (no Openness dependency).

V19 watch tables cannot be created row-by-row through the typed Openness API
(Entries.Create only creates a comment row). The supported path is:
Export XML -> edit rows -> Import(Override) -> Export again and read back.

Pure XML logic lives here so it can be unit-tested without TIA Portal.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Iterable

TABLE_TAG = "SW.WatchAndForceTables.PlcWatchTable"
ENTRY_TAG = "SW.WatchAndForceTables.PlcWatchTableEntry"
READONLY_ENTRY_ATTRS = ("ModifyIntention",)
TRIGGERS = {
    "Permanent", "PermanentAtStart", "OnceOnlyAtStart",
    "PermanentAtEnd", "OnceOnlyAtEnd", "OnceOnlyAtStop",
}
_ABS_RE = re.compile(r"^(DB\d+\.)?(DB[XBWD]|[IQMEA][BWD]?|P[IQ][BWD]?)\d+(\.\d+)?$", re.I)


def lname(tag: str) -> str:
    return tag.split("}", 1)[-1]


def attribute_for(address: str) -> str:
    text = (address or "").strip()
    if text.startswith("%"):
        return "Address"
    if text.startswith('"'):
        return "Name"
    return "Address" if _ABS_RE.match(text) else "Name"


def quote_symbol(symbol: str) -> str:
    text = (symbol or "").strip()
    if not text or text.startswith('"'):
        return text
    dot = text.find(".")
    return ('"' + text + '"') if dot < 0 else ('"' + text[:dot] + '"' + text[dot:])


def same_symbol(a: str, b: str) -> bool:
    return quote_symbol(a).lower() == quote_symbol(b).lower()


def table_element(doc: ET.Element) -> ET.Element:
    if lname(doc.tag) == TABLE_TAG:
        return doc
    for e in doc.iter():
        if lname(e.tag) == TABLE_TAG:
            return e
    raise ValueError("XML holds no " + TABLE_TAG)


def table_name(doc: ET.Element) -> str:
    t = table_element(doc)
    al = _child(t, "AttributeList")
    if al is None:
        return ""
    n = _child(al, "Name")
    if n is None:
        return ""
    return n.text or ""


def entries(doc: ET.Element) -> list[ET.Element]:
    t = table_element(doc)
    ol = _child(t, "ObjectList")
    if ol is None:
        return []
    return [e for e in ol if lname(e.tag) == ENTRY_TAG]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    for e in el:
        if lname(e.tag) == name:
            return e
    return None


def _attr_list(entry: ET.Element) -> ET.Element:
    al = _child(entry, "AttributeList")
    if al is None:
        al = ET.SubElement(entry, "AttributeList")
    return al


def _get_text(al: ET.Element, name: str) -> str:
    e = _child(al, name)
    return (e.text or "") if e is not None else ""


def _set_text(al: ET.Element, name: str, value: str):
    e = _child(al, name)
    if e is None:
        ET.SubElement(al, name).text = str(value)
    else:
        e.text = str(value)


def _remove_children(al: ET.Element, name: str) -> int:
    n = 0
    for e in [c for c in al if lname(c.tag) == name]:
        al.remove(e)
        n += 1
    return n


def _norm_address(a: str) -> str:
    return (a or "").strip().lstrip("%").strip().lower()


def norm_address(a: str) -> str:
    return _norm_address(a)


def find_entry(doc: ET.Element, address: str) -> ET.Element | None:
    kind = attribute_for(address)
    for entry in entries(doc):
        al = _child(entry, "AttributeList")
        if al is None:
            continue
        val = _get_text(al, kind)
        if not val:
            continue
        if kind == "Address":
            if _norm_address(val) == _norm_address(address):
                return entry
        elif same_symbol(val, address):
            return entry
    return None


def next_id(doc: ET.Element) -> str:
    mx = -1
    for e in doc.iter():
        v = e.attrib.get("ID")
        if v:
            try:
                mx = max(mx, int(v, 16))
            except ValueError:
                pass
    return format(mx + 1, "X")


def strip_readonly(doc: ET.Element) -> int:
    removed = 0
    for entry in entries(doc):
        al = _child(entry, "AttributeList")
        if al is None:
            continue
        for name in READONLY_ENTRY_ATTRS:
            removed += _remove_children(al, name)
    return removed


def reorder_attributes(al: ET.Element):
    ordered = sorted(list(al), key=lambda e: lname(e.tag))
    for e in list(al):
        al.remove(e)
    for e in ordered:
        al.append(e)


def upsert(doc: ET.Element, address: str, modify_value: str, trigger: str = "OnceOnlyAtStart") -> str:
    if trigger not in TRIGGERS:
        raise ValueError(f"unsupported trigger: {trigger}")
    if not str(modify_value).strip():
        raise ValueError("modify_value must not be empty")
    kind = attribute_for(address)
    value = quote_symbol(address) if kind == "Name" else address.strip()
    entry = find_entry(doc, address)
    if entry is None:
        t = table_element(doc)
        ol = _child(t, "ObjectList")
        if ol is None:
            ol = ET.SubElement(t, "ObjectList")
        entry = ET.SubElement(ol, ENTRY_TAG, {"ID": next_id(doc), "CompositionName": "Entries"})
        al = ET.SubElement(entry, "AttributeList")
        _set_text(al, kind, value)
        action = "appended"
    else:
        al = _attr_list(entry)
        action = "updated"
    _set_text(al, "ModifyTrigger", trigger)
    _set_text(al, "ModifyValue", str(modify_value).strip())
    if _child(al, "MonitorTrigger") is None:
        _set_text(al, "MonitorTrigger", "Permanent")
    strip_readonly(doc)
    reorder_attributes(al)
    return action


@dataclass
class WatchRow:
    address: str
    name: str
    display_format: str
    modify_value: str
    modify_trigger: str
    monitor_trigger: str

    def to_dict(self) -> dict:
        return {
            "address": self.address, "name": self.name,
            "display_format": self.display_format,
            "modify_value": self.modify_value,
            "modify_trigger": self.modify_trigger,
            "monitor_trigger": self.monitor_trigger,
        }


def load_rows(xml_path_or_text: str | bytes) -> list[WatchRow]:
    if isinstance(xml_path_or_text, bytes):
        root = ET.fromstring(xml_path_or_text)
    elif xml_path_or_text.lstrip().startswith("<"):
        root = ET.fromstring(xml_path_or_text)
    else:
        tree = ET.parse(xml_path_or_text)
        root = tree.getroot()
    out = []
    for entry in entries(root):
        al = _child(entry, "AttributeList")
        if al is None:
            continue
        # TIA omits attributes equal to their default on export; both triggers
        # default to Permanent in a watch-table entry.
        mv = _get_text(al, "ModifyValue")
        mt = _get_text(al, "ModifyTrigger") or "Permanent"
        mon = _get_text(al, "MonitorTrigger") or "Permanent"
        out.append(WatchRow(
            address=_get_text(al, "Address"),
            name=_get_text(al, "Name"),
            display_format=_get_text(al, "DisplayFormat"),
            modify_value=mv,
            modify_trigger=mt,
            monitor_trigger=mon,
        ))
    return out


def parse_xml(xml_text: str | bytes) -> ET.Element:
    return ET.fromstring(xml_text)


def to_xml_string(root: ET.Element) -> str:
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + body
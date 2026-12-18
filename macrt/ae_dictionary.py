"""Apple Event application dictionaries ('aete' resources).

The dictionary is what a scripter sees: suites of events and classes,
with their four-character codes, argument/property types and enumerators.
It is also the contract an automation agent needs to probe or call an
application's events without guessing four-character codes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .macfile import open_application
from .resfork import read_fork


class AeteError(ValueError):
    """A malformed aete resource."""


def _pstr(data: bytes, at: int) -> tuple[str, int]:
    if at < 0 or at >= len(data):
        raise AeteError("Pascal string starts past the resource")
    length = data[at]
    end = at + 1 + length
    if end > len(data):
        raise AeteError("Pascal string runs past the resource")
    text = data[at + 1:end].decode("mac_roman", "replace")
    if end % 2:                     # word-aligned in aete resources
        end += 1
    return text, end


def _u16(data: bytes, at: int) -> int:
    if at + 2 > len(data):
        raise AeteError("word runs past the resource")
    return int.from_bytes(data[at:at + 2], "big")


def _u32(data: bytes, at: int) -> int:
    if at + 4 > len(data):
        raise AeteError("long word runs past the resource")
    return int.from_bytes(data[at:at + 4], "big")


def _code(data: bytes, at: int) -> str:
    if at + 4 > len(data):
        raise AeteError("four-character code runs past the resource")
    return data[at:at + 4].decode("mac_roman", "replace")


def parse_aete(data: bytes) -> List[Dict[str, Any]]:
    """Parse an 'aete' resource into a list of suites."""
    suites: List[Dict[str, Any]] = []
    pos = 0
    count = _u16(data, pos)
    pos += 2
    for _ in range(count):
        name, pos = _pstr(data, pos)
        suite_id = _u32(data, pos)
        pos += 4
        code = _code(data, pos)
        pos += 4
        description, pos = _pstr(data, pos)
        suite = {"name": name, "id": suite_id, "code": code,
                 "description": description, "events": [], "classes": [],
                 "comparisons": [], "enumerations": []}

        n = _u16(data, pos)
        pos += 2
        for _ in range(n):
            ename, pos = _pstr(data, pos)
            eid = _u32(data, pos)
            pos += 4
            ecode = _code(data, pos)
            pos += 4
            edesc, pos = _pstr(data, pos)
            reply = _code(data, pos)
            pos += 4
            event = {"name": ename, "id": eid, "code": ecode,
                     "description": edesc, "reply_type": reply,
                     "arguments": []}
            na = _u16(data, pos)
            pos += 2
            for _ in range(na):
                aname, pos = _pstr(data, pos)
                atype = _code(data, pos)
                pos += 4
                adesc, pos = _pstr(data, pos)
                flags = _u16(data, pos)
                pos += 2
                event["arguments"].append({
                    "name": aname, "type": atype,
                    "description": adesc, "required": bool(flags & 1)})
            suite["events"].append(event)

        n = _u16(data, pos)
        pos += 2
        for _ in range(n):
            cname, pos = _pstr(data, pos)
            ccode = _code(data, pos)
            pos += 4
            cdesc, pos = _pstr(data, pos)
            klass = {"name": cname, "code": ccode,
                     "description": cdesc, "properties": []}
            np = _u16(data, pos)
            pos += 2
            for _ in range(np):
                pname, pos = _pstr(data, pos)
                pcode = _code(data, pos)
                pos += 4
                ptype = _code(data, pos)
                pos += 4
                pdesc, pos = _pstr(data, pos)
                flags = _u16(data, pos)
                pos += 2
                klass["properties"].append({
                    "name": pname, "code": pcode, "type": ptype,
                    "description": pdesc, "required": bool(flags & 1)})
            suite["classes"].append(klass)

        n = _u16(data, pos)
        pos += 2
        for _ in range(n):
            cname, pos = _pstr(data, pos)
            ccode = _code(data, pos)
            pos += 4
            cdesc, pos = _pstr(data, pos)
            suite["comparisons"].append({"name": cname, "code": ccode,
                                         "description": cdesc})

        n = _u16(data, pos)
        pos += 2
        for _ in range(n):
            ename, pos = _pstr(data, pos)
            ecode = _code(data, pos)
            pos += 4
            edesc, pos = _pstr(data, pos)
            enum = {"name": ename, "code": ecode, "description": edesc,
                    "enumerators": []}
            ne = _u16(data, pos)
            pos += 2
            for _ in range(ne):
                iname, pos = _pstr(data, pos)
                icode = _code(data, pos)
                pos += 4
                idesc, pos = _pstr(data, pos)
                enum["enumerators"].append({"name": iname, "code": icode,
                                            "description": idesc})
            suite["enumerations"].append(enum)
        suites.append(suite)
    return suites


def dictionaries(path) -> List[Dict[str, Any]]:
    """All aete dictionaries in an application, as JSON-ready data."""
    app = open_application(path)
    out: List[Dict[str, Any]] = []
    for resource in read_fork(app.rsrc):
        if resource.type not in (b"aete", b"aeut"):
            continue
        out.append({
            "resource": resource.type.decode("ascii"),
            "id": resource.id,
            "name": resource.name.decode("mac_roman", "replace")
                    if resource.name else "",
            "suites": parse_aete(resource.data),
        })
    return out


def main() -> None:
    import sys

    if len(sys.argv) < 2:
        print("usage: python -m macrt.ae_dictionary APP", file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps(dictionaries(Path(sys.argv[1])), indent=2,
                     ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()

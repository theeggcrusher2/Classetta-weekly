"""Probe and call an application's Apple Events from Python.

Combined with ``macrt.ae_dictionary`` this gives an agent the event codes
and the means to invoke them without a GUI or script editor.
"""

from __future__ import annotations

import struct
from typing import Dict, Optional, Tuple

from .m68k import glue_aevents as ae
from .m68k.trapdefs import TRAP_NAMES  # noqa: F401 - keeps trap names loaded


def _code(text: str) -> int:
    if len(text) != 4:
        raise ValueError(f"four-character code expected, got {text!r}")
    return int.from_bytes(text.encode("mac_roman"), "big")


def call(guest, event_class: str, event_id: str,
         params: Optional[Dict[str, Tuple[str, bytes]]] = None) -> Tuple[int, bytes]:
    """Send an Apple event to the guest application itself.

    ``params`` maps a four-character keyword to ``(type, data)`` pairs.
    Returns ``(result_code, reply_event_bytes)``.
    """
    result = guest.ptr(bytes(4))
    psn = struct.pack(">II", 0, ae.kCurrentProcess)
    target = guest.ptr(bytes(4))
    psn_data = guest.ptr(psn)
    err = guest("AECreateDesc", _code("psn "), psn_data, len(psn), target)
    if err != ae.noErr:
        return err, b""
    err = guest("AECreateAppleEvent", _code(event_class), _code(event_id),
                target, 0, 0, result)
    if err != ae.noErr:
        return err, b""
    event = result  # AESend takes the pointer to the event descriptor
    for keyword, (typename, data) in (params or {}).items():
        data_ptr = guest.ptr(data)
        err = guest("AEPutParamPtr", event, _code(keyword), _code(typename),
                    data_ptr, len(data))
        if err != ae.noErr:
            return err, b""
    reply = guest.ptr(bytes(4))
    err = guest("AESend", event, reply, ae.kAEWaitReply, 0, 0, 0, 0)
    if err != ae.noErr:
        return err, b""
    return ae.noErr, bytes(guest.mem.read(guest.mem.r32(reply), 64))


def installed_handlers(guest) -> Dict[Tuple[str, str], int]:
    """Event (class, id) pairs the application has installed handlers for."""
    state = ae.state(guest)
    return {(cls.decode("mac_roman", "replace"),
             eid.decode("mac_roman", "replace")): 1
            for (is_sys, cls, eid) in state.handlers}

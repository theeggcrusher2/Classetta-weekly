"""Apple Event dictionaries and remote event calls."""

import struct

from macrt.ae_dictionary import parse_aete
from macrt.ae_remote import call, installed_handlers
from macrt.guest import Guest


def _pstr(text: str) -> bytes:
    data = text.encode("mac_roman")
    out = bytes([len(data)]) + data
    return out + (b"\0" if len(out) % 2 else b"")


def _aete() -> bytes:
    out = bytearray(struct.pack(">H", 1))       # one suite
    out += _pstr("Test Suite")
    out += struct.pack(">I", 1) + b"test"
    out += _pstr("A suite for tests")
    out += struct.pack(">H", 1)                  # one event
    out += _pstr("Do Thing")
    out += struct.pack(">I", 2) + b"dosc"
    out += _pstr("Does a thing")
    out += b"TEXT"
    out += struct.pack(">H", 1)                  # one argument
    out += _pstr("what") + b"TEXT" + _pstr("The text") + struct.pack(">H", 1)
    out += struct.pack(">H", 1)                  # one class
    out += _pstr("Document") + b"docu" + _pstr("A document")
    out += struct.pack(">H", 1)                  # one property
    out += _pstr("name") + b"name" + b"TEXT" + _pstr("Its name")
    out += struct.pack(">H", 0)
    out += struct.pack(">H", 0)                  # no comparisons
    out += struct.pack(">H", 1)                  # one enumeration
    out += _pstr("Kinds") + b"kind" + _pstr("Kinds of things")
    out += struct.pack(">H", 1)
    out += _pstr("fast") + b"fast" + _pstr("Fast one")
    return bytes(out)


def test_parse_aete():
    suites = parse_aete(_aete())
    assert len(suites) == 1
    suite = suites[0]
    assert suite["code"] == "test"
    assert suite["events"][0]["code"] == "dosc"
    assert suite["events"][0]["arguments"][0]["required"]
    assert suite["classes"][0]["properties"][0]["type"] == "TEXT"
    assert suite["enumerations"][0]["enumerators"][0]["code"] == "fast"


def test_remote_call_to_installed_handler(qapp):
    guest = Guest()
    guest.procs[0x1000] = lambda event_p, reply_p, refcon: 0
    assert guest("AEInstallEventHandler", 0x6d697363, 0x646f7363, 0x1000, 9, False) == 0
    assert ("misc", "dosc") in installed_handlers(guest)
    err, reply = call(guest, "misc", "dosc", {"----": ("TEXT", b"hello")})
    assert err == 0
    assert reply

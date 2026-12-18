"""Open Transport driver: endpoint management over host sockets."""

import socket
import threading

from macrt.opentransport import (OTDriver, OTEndpoint, OTInetAddress,
                                 kOTNoError, kOTBadReferenceErr,
                                 T_LISTEN, T_CONNECT, T_DATA)


class _Mem:
    def __init__(self):
        self.bytes = {}

    def r8(self, a):
        return self.bytes.get(a, 0)

    def w8(self, a, v):
        self.bytes[a] = v & 0xFF

    def w16(self, a, v):
        v &= 0xFFFF
        self.bytes[a] = v >> 8
        self.bytes[a + 1] = v & 0xFF

    def w32(self, a, v):
        v &= 0xFFFFFFFF
        for i in range(4):
            self.bytes[a + i] = (v >> (24 - 8 * i)) & 0xFF

    def read(self, a, n):
        return bytes(self.bytes.get(a + i, 0) for i in range(n))

    def r32(self, a):
        return (self.bytes.get(a, 0) << 24) | (self.bytes.get(a + 1, 0) << 16) | \
               (self.bytes.get(a + 2, 0) << 8) | self.bytes.get(a + 3, 0)

    def write(self, a, data):
        for i, b in enumerate(data):
            self.bytes[a + i] = b


class _Heap:
    def __init__(self):
        self.at = 0x10000

    def new_ptr(self, size, clear=False):
        p = self.at
        self.at += (size + 15) & ~15
        return p

    def dispose_ptr(self, p):
        pass


class _Process:
    def __init__(self):
        self.heap = _Heap()


class _Runner:
    def __init__(self):
        self.mem = _Mem()
        self.process = _Process()


def test_endpoint_open_close():
    r = _Runner()
    d = OTDriver(r)
    assert d.init() == kOTNoError
    out = 0x200
    assert d.open_endpoint(1, b"tcp", 0, out) == kOTNoError
    assert r.mem.r32(out) == 1  # first handle
    assert d.close_provider(1) == kOTNoError
    assert d.close_provider(1) == kOTBadReferenceErr


def test_bind_connect_send_recv_loopback():
    r = _Runner()
    d = OTDriver(r)
    d.init()
    # server: bind + listen
    out = 0x200
    d.open_endpoint(1, b"tcp", 0, out)
    srv = r.mem.r32(out)
    addr = OTInetAddress(address=0x7F000001, port=45454)  # 127.0.0.1
    assert d.bind(srv, addr, 16) == kOTNoError
    assert d.listen(srv) == kOTNoError

    # client: connect (after server is listening)
    out2 = 0x300
    d.open_endpoint(1, b"tcp", 0, out2)
    cli = r.mem.r32(out2)
    assert d.connect(cli, addr, 16) == kOTNoError

    # server accepts
    out3 = 0x400
    assert d.accept(srv, out3) == kOTNoError
    new_ep = r.mem.r32(out3)
    assert new_ep != 0

    # client sends, server receives
    r.mem.write(0x500, b"hello")
    assert d.send(cli, 0x500, 5, 0) == 5
    r.mem.write(0x600, b"\0" * 16)
    got = d.receive(new_ep, 0x600, 16, 0)
    assert got == 5
    assert r.mem.read(0x600, 5) == b"hello"

    d.close_provider(cli)
    d.close_provider(new_ep)
    d.close_provider(srv)


def test_inet_address_roundtrip():
    r = _Runner()
    d = OTDriver(r)
    out = 0x200
    # init inet address with port 80
    assert d.init_inet_address(0, 80, out) == kOTNoError
    data = r.mem.read(out, 16)
    addr = OTInetAddress.unpack(data)
    assert addr.port == 80
    # string to address
    r.mem.write(0x300, b"127.0.0.1\0")
    out2 = 0x400
    assert d.inet_string_to_address(0x300, out2) == kOTNoError
    data2 = r.mem.read(out2, 16)
    addr2 = OTInetAddress.unpack(data2)
    assert addr2.address != 0


def test_mem_helpers():
    r = _Runner()
    d = OTDriver(r)
    d.memzero(0x100, 16)
    assert r.mem.read(0x100, 16) == b"\0" * 16
    d.memset(0x200, 0x41, 4)
    assert r.mem.read(0x200, 4) == b"AAAA"
    r.mem.write(0x300, b"abcd")
    d.memcpy(0x400, 0x300, 4)
    assert r.mem.read(0x400, 4) == b"abcd"
    d.strcopy(0x500, 0x300)
    assert r.mem.read(0x500, 5) == b"abcd\0"


def test_endpoint_state_and_count():
    r = _Runner()
    d = OTDriver(r)
    d.init()
    out = 0x200
    d.open_endpoint(1, b"tcp", 0, out)
    ep = r.mem.r32(out)
    assert d.get_endpoint_state(ep) == 0  # closed
    assert d.count_data_bytes(ep) == 0
    d.close_provider(ep)


def test_notifier_delivery(monkeypatch):
    r = _Runner()
    d = OTDriver(r)
    d.init()
    out = 0x200
    d.open_endpoint(1, b"tcp", 0, out)
    ep = r.mem.r32(out)
    # install a notifier UPP that points to address 0x1000 (not real code)
    calls = []
    r._call_notifier = lambda upp, ev, res, ctx: calls.append((upp, ev, res, ctx))
    d.install_notifier(ep, 0x1000, 0x2000)
    d._notify(ep, T_CONNECT, kOTNoError)
    assert calls == [(0x1000, T_CONNECT, kOTNoError, 0x2000)]
    d.close_provider(ep)


def test_look_idle():
    r = _Runner()
    d = OTDriver(r)
    d.init()
    out = 0x200
    d.open_endpoint(1, b"tcp", 0, out)
    ep = r.mem.r32(out)
    assert d.look(ep) == 0
    assert d.idle(ep) == 0
    d.close_provider(ep)

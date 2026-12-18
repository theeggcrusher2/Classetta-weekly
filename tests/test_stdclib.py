"""StdCLib import bindings: string, memory, heap and stdio routines."""

from macrt.ppc.imports import HANDLERS, _clib_printf


class _Mem:
    def __init__(self, data=None):
        self.bytes = dict(data or {})

    def r8(self, a):
        return self.bytes.get(a, 0)

    def w8(self, a, v):
        self.bytes[a] = v & 0xFF

    def r16s(self, a):
        v = (self.bytes.get(a, 0) << 8) | self.bytes.get(a + 1, 0)
        return v - 0x10000 if v >= 0x8000 else v

    def w16(self, a, v):
        v &= 0xFFFF
        self.bytes[a] = v >> 8
        self.bytes[a + 1] = v & 0xFF

    def r32(self, a):
        return (self.bytes.get(a, 0) << 24) | (self.bytes.get(a + 1, 0) << 16) | \
               (self.bytes.get(a + 2, 0) << 8) | self.bytes.get(a + 3, 0)

    def w32(self, a, v):
        v &= 0xFFFFFFFF
        for i in range(4):
            self.bytes[a + i] = (v >> (24 - 8 * i)) & 0xFF

    def read(self, a, n):
        return bytes(self.bytes.get(a + i, 0) for i in range(n))

    def write(self, a, data):
        for i, b in enumerate(data):
            self.bytes[a + i] = b


class _Cpu:
    def __init__(self, regs=None):
        self.regs = regs or {}

    def r(self, n):
        return self.regs.get(n, 0)


class _Heap:
    def __init__(self):
        self.at = 0x10000

    def new_ptr(self, size, clear=False):
        p = self.at
        self.at += (size + 15) & ~15
        return p

    def dispose_ptr(self, p):
        pass


class _T:
    def __init__(self):
        self.mem = _Mem()
        self.process = type("P", (), {"heap": _Heap()})()


def _put(t, addr, s):
    t.mem.write(addr, s.encode("latin-1") + b"\0")


def test_handlers_registered():
    for name in ("strlen", "memset", "memcpy", "malloc", "free", "strcpy",
                 "strcmp", "sprintf", "rand", "srand", "atoi", "abs"):
        assert name in HANDLERS


def test_strlen():
    t = _T()
    _put(t, 0x100, "hello")
    assert HANDLERS["strlen"](t, _Cpu({3: 0x100})) == 5


def test_memset_and_memcpy():
    t = _T()
    HANDLERS["memset"](t, _Cpu({3: 0x100, 4: 0x41, 5: 4}))
    assert t.mem.read(0x100, 4) == b"AAAA"
    HANDLERS["memcpy"](t, _Cpu({3: 0x200, 4: 0x100, 5: 4}))
    assert t.mem.read(0x200, 4) == b"AAAA"


def test_string_ops():
    t = _T()
    _put(t, 0x100, "hello")
    _put(t, 0x200, " world")
    HANDLERS["strcpy"](t, _Cpu({3: 0x300, 4: 0x100}))
    assert t.mem.read(0x300, 6) == b"hello\0"
    HANDLERS["strcat"](t, _Cpu({3: 0x300, 4: 0x200}))
    assert t.mem.read(0x300, 12) == b"hello world\0"
    assert HANDLERS["strcmp"](t, _Cpu({3: 0x100, 4: 0x300})) != 0


def test_malloc_free():
    t = _T()
    p = HANDLERS["malloc"](t, _Cpu({3: 32}))
    assert p != 0
    assert HANDLERS["free"](t, _Cpu({3: p})) == 0


def test_rand_srand():
    HANDLERS["srand"](_T(), _Cpu({3: 42}))
    a = HANDLERS["rand"](_T(), _Cpu())
    b = HANDLERS["rand"](_T(), _Cpu())
    assert 0 <= a <= 0x7FFFFFFF and 0 <= b <= 0x7FFFFFFF
    assert a != b


def test_abs_atoi():
    assert HANDLERS["abs"](_T(), _Cpu({3: 0xFFFFFFF9})) == 7
    t = _T()
    _put(t, 0x100, "-42xyz")
    assert HANDLERS["atoi"](t, _Cpu({3: 0x100})) == (-42) & 0xFFFFFFFF


def test_printf():
    t = _T()
    out = _clib_printf(t, "%d %x %s %c %%", [0xFFFFFFFE, 255, 0x100, 0x41])
    # %s reads the guest string at 0x100; seed it
    _put(t, 0x100, "hi")
    out = _clib_printf(t, "%d %x %s %c %%", [0xFFFFFFFE, 255, 0x100, 0x41])
    assert out == "-2 ff hi A %", out


def test_sprintf():
    t = _T()
    _put(t, 0x200, "%d=%x")
    n = HANDLERS["sprintf"](t, _Cpu({3: 0x100, 4: 0x200, 5: 10, 6: 255}))
    assert t.mem.read(0x100, 6) == b"10=ff\0"
    assert n == 5

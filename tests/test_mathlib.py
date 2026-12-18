"""MathLib / SANE import bindings: floating-point and decimal conversions."""

import math
import struct

from macrt.ppc.imports import (
    _math_dec2num, _math_dec2str, _math_num2dec, _math_str2dec,
    _math_ldexp, _math_frexp, _math_modf, _math_fpclassify, HANDLERS,
)


class _Mem:
    """Minimal guest memory: byte-addressed dict."""

    def __init__(self):
        self.bytes = {}

    def w8(self, a, v):
        self.bytes[a] = v & 0xFF

    def r8(self, a):
        return self.bytes.get(a, 0)

    def w16(self, a, v):
        v &= 0xFFFF
        self.bytes[a] = v >> 8
        self.bytes[a + 1] = v & 0xFF

    def r16s(self, a):
        v = (self.bytes.get(a, 0) << 8) | self.bytes.get(a + 1, 0)
        return v - 0x10000 if v >= 0x8000 else v

    def w32(self, a, v):
        v &= 0xFFFFFFFF
        for i in range(4):
            self.bytes[a + i] = (v >> (24 - 8 * i)) & 0xFF

    def write(self, a, data):
        for i, b in enumerate(data):
            self.bytes[a + i] = b

    def read(self, a, n):
        return bytes(self.bytes.get(a + i, 0) for i in range(n))


class _Cpu:
    """Minimal PPC CPU mock: GPRs and FPRs as doubles."""

    def __init__(self, regs=None, fprs=None):
        self.regs = regs or {}
        self.fprs = fprs or {}

    def r(self, n):
        return self.regs.get(n, 0)

    def set_r(self, n, v):
        self.regs[n] = v & 0xFFFFFFFF

    def f(self, n):
        return self.fprs.get(n, 0.0)

    def set_f(self, n, v):
        self.fprs[n] = v


class _T:
    def __init__(self):
        self.mem = _Mem()
        self.system = type("S", (), {"model": type("M", (), {"color": True})()})()


def _arg(cpu, n):
    return cpu.r(2 + n)


def test_math_handlers_registered():
    for name in ("sqrt", "pow", "sin", "cos", "num2dec", "dec2num",
                 "dec2str", "str2dec", "ldexp", "frexp", "modf"):
        assert name in HANDLERS, name


def test_unary_math():
    cases = [("sin", 0.0), ("cos", 0.0), ("tan", 0.0),
             ("exp", 1.0), ("log", math.e), ("sqrt", 144.0),
             ("fabs", -3.5)]
    for name, x in cases:
        cpu = _Cpu(fprs={1: x})
        HANDLERS[name](_T(), cpu)
        expected = getattr(math, name)(x)
        assert cpu.f(1) == expected, name


def test_binary_math():
    cpu = _Cpu(fprs={1: 3.0, 2: 4.0})
    HANDLERS["pow"](_T(), cpu)
    assert cpu.f(1) == 81.0


def test_ldexp():
    cpu = _Cpu(regs={3: 3}, fprs={1: 0.5})
    _math_ldexp(_T(), cpu)
    assert cpu.f(1) == 4.0


def test_frexp():
    t = _T()
    cpu = _Cpu(regs={3: 0x2000}, fprs={1: 8.0})
    _math_frexp(t, cpu)
    assert cpu.f(1) == 0.5
    assert t.mem.read(0x2000, 4) == struct.pack(">I", 4)  # exp in int*


def test_modf():
    t = _T()
    iptr = 0x3000
    cpu = _Cpu(regs={3: iptr}, fprs={1: 3.75})
    _math_modf(t, cpu)
    assert cpu.f(1) == 0.75
    assert struct.unpack(">d", t.mem.read(iptr, 8))[0] == 3.0


def test_fpclassify():
    for value, cls in [(0.0, 0), (float("inf"), 1), (float("nan"), 2), (1.5, 3)]:
        cpu = _Cpu(fprs={1: value})
        _math_fpclassify(_T(), cpu)
        assert cpu.regs[3] == cls, value


def test_num2dec_roundtrip():
    t = _T()
    f, d = 0x100, 0x200
    t.mem.w16(f + 2, 6)  # 6 significant digits, FLOATDECIMAL
    cpu = _Cpu(regs={3: f, 4: d}, fprs={1: 123.45})
    _math_num2dec(t, cpu)
    # decoded back
    back = _Cpu(regs={3: d})
    _math_dec2num(t, back)
    assert abs(back.f(1) - 123.45) < 1e-9


def test_num2dec_small_and_negative():
    t = _T()
    f, d = 0x100, 0x200
    t.mem.w16(f + 2, 6)
    for x in (0.00123, -0.00123, 1234.0, -987.0):
        cpu = _Cpu(regs={3: f, 4: d}, fprs={1: x})
        _math_num2dec(t, cpu)
        back = _Cpu(regs={3: d})
        _math_dec2num(t, back)
        assert abs(back.f(1) - x) < 1e-6, x


def test_dec2str():
    t = _T()
    f, d, s = 0x100, 0x200, 0x300
    t.mem.w16(f + 2, 6)
    cpu = _Cpu(regs={3: f, 4: d, 5: s}, fprs={1: 123.45})
    _math_num2dec(t, cpu)
    _math_dec2str(t, _Cpu(regs={3: f, 4: d, 5: s}))
    out = t.mem.read(s, 32).split(b"\0")[0].decode("ascii")
    assert out == "123.45", out


def test_str2dec_roundtrip():
    t = _T()
    s, ix, d, valid = 0x100, 0x200, 0x300, 0x400
    for text in (b"123.45xyz", b"-0.00123", b"42"):
        # reset memory
        t = _T()
        t.mem.write(s, text + b"\0")
        cpu = _Cpu(regs={3: s, 4: ix, 5: d, 6: valid})
        _math_str2dec(t, cpu)
        back = _Cpu(regs={3: d})
        _math_dec2num(t, back)
        expected = float(text.split(b"x")[0].decode("ascii"))
        assert abs(back.f(1) - expected) < 1e-6, (text, back.f(1))
        assert t.mem.r16s(valid) == 0

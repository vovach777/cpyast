"""Shared process runtime. Registered as sys.modules['cpyast_rt'].

Memory model follows otcc_py: a bytearray plus memoryview casts, and a Ptr
(buffer, byte offset, element format). Signed arithmetic stays on Python int
and is checked only at landing points unless --trap. Unsigned values live in
the ring 2**150; the nominal width is applied at observation points.
"""

from __future__ import annotations

import math
import struct
import os
import re
import sys
from functools import cmp_to_key

_LIBM_CBRT = None

M150 = (1 << 150) - 1
_I32 = "i" if memoryview(bytearray(4)).cast("i").itemsize == 4 else "l"
_U32 = "I" if memoryview(bytearray(4)).cast("I").itemsize == 4 else "L"

FMTSZ = {
    "b": 1,
    "B": 1,
    "h": 2,
    "H": 2,
    "i": 4,
    "I": 4,
    "q": 8,
    "Q": 8,
    "P": 8,
    "f": 4,
    "d": 8,
}

# Canonical names used by the compiler. Access is little-endian via struct,
# so a cast that changes element width stays correct at any byte offset.
F_I32 = "i"
F_U32 = "I"

_STRUCT = {
    "b": "b",
    "B": "B",
    "h": "<h",
    "H": "<H",
    "i": "<i",
    "I": "<I",
    "q": "<q",
    "Q": "<Q",
    "f": "<f",
    "d": "<d",
}


class Flow(Exception):
    """Structured break/continue. target is the loop id."""

    def __init__(self, kind: str, target: int):
        self.kind = kind
        self.target = target


class RTError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class Buf:
    __slots__ = ("raw", "size", "alloc", "ro", "freed", "base", "views", "ptrs", "line", "tag")

    def __init__(self, size: int, *, ro: bool = False, line: int = 0, tag: str = "malloc"):
        size = 0 if size < 0 else size
        pad = (8 - (size % 8)) % 8
        self.raw = bytearray(size + pad)
        self.size = size
        self.alloc = size + pad
        self.ro = ro
        self.freed = False
        self.base = memoryview(self.raw)
        self.views: dict[str, memoryview] = {"B": self.base}
        self.ptrs: dict[int, object] = {}
        self.line = line
        self.tag = tag

    def view(self, fmt: str) -> memoryview:
        if fmt in self.views:
            return self.views[fmt]
        es = FMTSZ[fmt]
        usable = self.size - (self.size % es)
        # Logical size, not the alignment pad. A too-large index raises
        # IndexError instead of silently touching the pad.
        mv = self.base[:usable].cast(fmt)
        self.views[fmt] = mv
        return mv


class ElemView:
    """Unaligned element access. Same indexing as a memoryview, including bounds."""

    __slots__ = ("buf", "bo", "es", "code", "n", "ro")

    def __init__(self, buf: Buf, bo: int, es: int, fmt: str, n: int, ro: bool):
        self.buf = buf
        self.bo = bo
        self.es = es
        self.code = _STRUCT[fmt]
        self.n = n
        self.ro = ro

    def __getitem__(self, i: int) -> int:
        if self.buf.freed:
            raise ValueError("released memoryview")
        if i < 0 or i >= self.n:
            raise IndexError(i)
        return struct.unpack_from(self.code, self.buf.raw, self.bo + i * self.es)[0]

    def __setitem__(self, i: int, v: int) -> None:
        if self.ro:
            raise TypeError("cannot modify read-only memory")
        if self.buf.freed:
            raise ValueError("released memoryview")
        if i < 0 or i >= self.n:
            raise IndexError(i)
        if self.code in ("<f", "<d"):
            struct.pack_into(self.code, self.buf.raw, self.bo + i * self.es, float(v))
        else:
            struct.pack_into(self.code, self.buf.raw, self.bo + i * self.es, int(v))


class Ptr:
    """A pointer that has moved off the start of its view.

    Same shape as otcc_py ``_Ptr``: the block is a memoryview ``b`` and ``o``
    is an element offset, which may be negative. ``p[i]`` indexes ``b[o + i]``.
    With ASan on, a negative combined index is a fault inside the object, so a
    constant index of 0 cannot skip it. Offset 0 is not a Ptr — callers get
    the memoryview itself and subscript it directly.
    """

    __slots__ = ("b", "o", "buf", "bo", "fmt", "ro", "es")

    def __init__(self, buf: Buf, bo: int, fmt: str, ro: bool = False):
        self.buf = buf
        self.bo = bo
        self.fmt = fmt
        self.ro = ro or buf.ro
        self.es = FMTSZ.get(fmt, 1)
        self.b = None
        self.o = 0
        if fmt == "P" or not self.es:
            return
        if bo % self.es == 0:
            mv = buf.view(fmt)
            self.b = mv.toreadonly() if self.ro else mv
            self.o = bo // self.es
            return
        nbytes = buf.size - bo
        n = 0 if nbytes < self.es else nbytes // self.es
        self.b = ElemView(buf, bo, self.es, fmt, n, self.ro)
        self.o = 0

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:
        return f"Ptr({self.fmt}@{self.bo})"

    def __eq__(self, other: object) -> bool:
        if other == 0 or other is None:
            return False
        if isinstance(other, Ptr):
            return (
                self.buf.raw is other.buf.raw
                and self.bo == other.bo
                and self.fmt == other.fmt
            )
        return NotImplemented

    def __hash__(self) -> int:
        return hash((id(self.buf.raw), self.bo, self.fmt))

    def __getitem__(self, i: int) -> int:
        if self.fmt == "P":
            rt = RT.current
            if rt is None:
                return 0
            return rt._rd_p(self, int(i))
        idx = self.o + int(i)
        rt = RT.current
        if rt is not None and rt.asan and idx < 0:
            rt.fail("out-of-bounds read before the block")
        return self.b[idx]  # type: ignore[index]

    def __setitem__(self, i: int, v: object) -> None:
        if self.ro:
            rt = RT.current
            if rt is not None:
                rt.fail("write to read-only memory")
            raise TypeError("cannot modify read-only memory")
        if self.fmt == "P":
            rt = RT.current
            if rt is not None:
                rt._wr_p(self, int(i), v)
            return
        idx = self.o + int(i)
        rt = RT.current
        if rt is not None and rt.asan and idx < 0:
            rt.fail("out-of-bounds write before the block")
        if self.fmt in ("f", "d"):
            self.b[idx] = v  # type: ignore[index]
        else:
            self.b[idx] = int(v)  # type: ignore[index]


class FileObj:
    __slots__ = ("kind", "fh", "eof", "err", "pushback")

    def __init__(self, kind: str, fh=None):
        self.kind = kind
        self.fh = fh
        self.eof = False
        self.err = False
        self.pushback: list[int] = []


class RT:
    Flow = Flow
    current: RT | None = None

    def __init__(self) -> None:
        self.reset()

    def reset(
        self,
        *,
        stdin: bytes = b"",
        argv: list[str] | None = None,
        trap: bool = False,
        asan: bool = True,
        mlong: int = 64,
    ) -> None:
        self.stdin = stdin
        self.ip = 0
        self._stdin_stream = None
        self._stdin_buf = b""
        self._stdin_bpos = 0
        self.out = bytearray()
        self.err = bytearray()
        self.trap = trap
        self.asan = asan
        self.mlong = 32 if mlong == 32 else 64
        self.live: dict[int, Buf] = {}
        self.refs: list = [None]
        self.file = "<input>"
        self.line = 1
        RT.current = self
        self.func = "main"
        self.exited: int | None = None
        self.rng = 1
        self.cstdin = FileObj("in")
        self.stdout = FileObj("out")
        self.stderr = FileObj("err")
        self.files: list[FileObj] = []
        self._errno_buf: Buf | None = None
        self._env_cache: dict[str, Ptr] = {}
        self._err_strs: dict[int, Ptr] = {}
        self._argv_strs = list(argv or ["prog"])
        self._argv_ptr: Ptr | int = 0

    # --- diagnostics -------------------------------------------------------

    def at(self, file: str, line: int, func: str | None = None) -> None:
        self.file = file or self.file
        self.line = int(line or 1)
        if func:
            self.func = func

    def locate_tb(self, tb: object) -> tuple[str, int, str]:
        best: tuple[str, int, str] | None = None
        best_ln = -1
        while tb is not None:
            frame = tb.tb_frame  # type: ignore[attr-defined]
            mp = frame.f_globals.get("_LMAP")
            if isinstance(mp, dict) and mp:
                key = (frame.f_code.co_name, tb.tb_lineno)  # type: ignore[attr-defined]
                hit = mp.get(key)
                if hit:
                    return hit[0], int(hit[1]), hit[2]
                name = frame.f_code.co_name
                ln = tb.tb_lineno  # type: ignore[attr-defined]
                for (fn, mapped), val in mp.items():
                    if fn == name and mapped <= ln and mapped >= best_ln:
                        best = (val[0], int(val[1]), val[2])
                        best_ln = mapped
            tb = tb.tb_next  # type: ignore[attr-defined]
        if best is not None:
            return best
        return self.file, self.line, self.func

    def locate(self) -> tuple[str, int, str]:
        frame = sys._getframe(1)
        best: tuple[str, int, str] | None = None
        best_ln = -1
        while frame is not None:
            mp = frame.f_globals.get("_LMAP")
            if isinstance(mp, dict) and mp:
                hit = mp.get((frame.f_code.co_name, frame.f_lineno))
                if hit:
                    return hit[0], int(hit[1]), hit[2]
                name = frame.f_code.co_name
                ln = frame.f_lineno
                for (fn, mapped), val in mp.items():
                    if fn == name and mapped <= ln and mapped >= best_ln:
                        best = (val[0], int(val[1]), val[2])
                        best_ln = mapped
            frame = frame.f_back
        if best is not None:
            return best
        return self.file, self.line, self.func

    def fail(self, msg: str) -> None:
        file, line, func = self.locate()
        raise RTError(f"{file}:{line}: in {func}(): runtime error: {msg}")

    # --- integer model -----------------------------------------------------

    def _mask_n(self, bits: int) -> int:
        return (1 << bits) - 1

    def to_u(self, v: int) -> int:
        """Signed or any int → unsigned ring 2**150."""
        return int(v) & M150

    def settle(self, v: int, bits: int) -> int:
        return int(v) & self._mask_n(bits)

    def to_s(self, v: int, bits: int) -> int:
        """Unsigned → signed two's complement of nominal width, quiet."""
        x = int(v) & self._mask_n(bits)
        sign = 1 << (bits - 1)
        if x >= sign:
            x -= 1 << bits
        return x

    def wrap_s(self, v: int, bits: int) -> int:
        """Explicit cast of a signed value into a narrower signed type."""
        return self.to_s(v, bits)

    def land_s(self, v: int, bits: int, what: str, tname: str) -> int:
        x = int(v)
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
        if x < lo or x > hi:
            self.fail(f"{what}: value {x} does not fit '{tname}'")
        return x

    def narrow_s(self, v: int, bits: int, tname: str) -> int:
        return self.land_s(v, bits, "implicit signed narrowing", tname)

    def fit_s(self, v: int, bits: int, tname: str) -> int:
        return self.land_s(v, bits, "signed overflow", tname)

    def _trap_s(self, v: int, bits: int, msg: str = "signed integer overflow") -> int:
        if self.trap:
            lo = -(1 << (bits - 1))
            hi = (1 << (bits - 1)) - 1
            if v < lo or v > hi:
                self.fail(msg)
        return v

    def add(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(int(a) + int(b), bits)
        return (int(a) + int(b)) & M150

    def sub(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(int(a) - int(b), bits)
        return (int(a) - int(b)) & M150

    def mul(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(int(a) * int(b), bits)
        return (int(a) * int(b)) & M150

    def neg(self, a: int, signed: int, bits: int) -> int:
        if signed:
            if self.trap and int(a) == -(1 << (bits - 1)):
                self.fail("signed integer overflow")
            return self._trap_s(-int(a), bits)
        return (-int(a)) & M150

    def bnot(self, a: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(~int(a), bits)
        return (~int(a)) & M150

    def band(self, a: int, b: int, signed: int, bits: int) -> int:
        r = int(a) & int(b)
        return r if signed else (r & M150)

    def bor(self, a: int, b: int, signed: int, bits: int) -> int:
        r = int(a) | int(b)
        return r if signed else (r & M150)

    def bxor(self, a: int, b: int, signed: int, bits: int) -> int:
        r = int(a) ^ int(b)
        return r if signed else (r & M150)

    def cdiv(self, a: int, b: int) -> int:
        if a >= 0 and b > 0:
            return a // b
        q = a // b
        if q < 0 and a % b:
            q += 1
        return q

    def cmod(self, a: int, b: int) -> int:
        if a >= 0 and b > 0:
            return a % b
        r = a % b
        if r and ((a < 0) != (b < 0)):
            r -= b
        return r

    def div(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            bb = int(b)
            if bb == 0:
                self.fail("division by zero")
            aa = int(a)
            lo = -(1 << (bits - 1))
            if self.trap and aa == lo and bb == -1:
                self.fail("division of minimum signed value by -1")
            return self._trap_s(self.cdiv(aa, bb), bits)
        bb = self.settle(b, bits)
        if bb == 0:
            self.fail("division by zero")
        return self.settle(a, bits) // bb

    def mod(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            bb = int(b)
            if bb == 0:
                self.fail("division by zero")
            aa = int(a)
            lo = -(1 << (bits - 1))
            if self.trap and aa == lo and bb == -1:
                self.fail("division of minimum signed value by -1")
            return self.cmod(aa, bb)
        bb = self.settle(b, bits)
        if bb == 0:
            self.fail("division by zero")
        return self.settle(a, bits) % bb

    def shl(self, a: int, b: int, signed: int, bits: int) -> int:
        bb = int(b)
        if signed:
            if self.trap:
                if bb < 0 or bb >= bits:
                    self.fail("shift exponent out of range")
                if int(a) < 0:
                    self.fail("left shift of negative value")
                return self._trap_s(int(a) << bb, bits)
            return int(a) << bb
        if self.trap and (bb < 0 or bb >= bits):
            # unsigned shift range is defined only for 0..bits-1; out of range is UB
            self.fail("shift exponent out of range")
        if bb < 0:
            bb = 0
        return (int(a) << bb) & M150

    def shr(self, a: int, b: int, signed: int, bits: int) -> int:
        bb = int(b)
        if signed:
            if self.trap and (bb < 0 or bb >= bits):
                self.fail("shift exponent out of range")
            if bb < 0:
                bb = 0
            return int(a) >> bb
        aa = self.settle(a, bits)
        if self.trap and (bb < 0 or bb >= bits):
            self.fail("shift exponent out of range")
        if bb < 0:
            bb = 0
        return aa >> bb

    def truth_s(self, v: int) -> bool:
        return int(v) != 0

    def truth_u(self, v: int, bits: int) -> bool:
        return self.settle(v, bits) != 0

    def cmp(self, op: str, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            aa, bb = int(a), int(b)
        else:
            aa, bb = self.settle(a, bits), self.settle(b, bits)
        r = {
            "<": aa < bb,
            ">": aa > bb,
            "<=": aa <= bb,
            ">=": aa >= bb,
            "==": aa == bb,
            "!=": aa != bb,
        }[op]
        return 1 if r else 0

    # --- memory ------------------------------------------------------------

    def _check_buf(self, p: Ptr) -> Buf:
        buf = p.buf
        if buf.freed or (self.asan and id(buf.raw) not in self.live and buf.tag == "malloc"):
            self.fail("use-after-free")
        return buf

    def _touch(self, p: object, i: int, es_write: bool) -> tuple[Buf, int, str]:
        if p == 0 or p is None:
            self.fail("null pointer dereference")
        if not isinstance(p, Ptr):
            self.fail("not a pointer")
        buf = self._check_buf(p)
        es = FMTSZ[p.fmt]
        bo = p.bo + int(i) * es
        if es_write and p.ro:
            self.fail("write to read-only memory")
        if bo < 0 or bo + es > buf.size:
            side = "before" if bo < 0 else "after"
            self.fail(f"out-of-bounds {('write' if es_write else 'read')} {side} the block")
        return buf, bo, p.fmt

    def _is_mem(self, p: object) -> bool:
        return isinstance(p, (Ptr, memoryview))

    def _buf_of(self, p: object) -> tuple[Buf, int]:
        """Block and byte offset. Does not check use-after-free."""
        if isinstance(p, Ptr):
            return p.buf, p.bo
        if isinstance(p, memoryview):
            try:
                obj = p.obj
            except ValueError:
                self.fail("use-after-free")
            buf = self.live.get(id(obj))
            if buf is None:
                self.fail("not a pointer")
            return buf, 0
        if p == 0 or p is None:
            self.fail("null pointer")
        self.fail("not a pointer")
        raise AssertionError

    def _meta(self, p: object) -> tuple[str, bool]:
        if isinstance(p, Ptr):
            return p.fmt, p.ro
        if isinstance(p, memoryview):
            fmt = p.format if p.format in FMTSZ else "B"
            return fmt, bool(p.readonly)
        return "B", False

    def _make(self, buf: Buf, bo: int, fmt: str, ro: bool) -> object:
        """memoryview while the element offset is 0, otherwise a Ptr.

        This is the otcc split: ``val[i]`` on a raw view in the hot loop,
        and the offset object only once pointer arithmetic has moved.
        """
        es = FMTSZ.get(fmt, 1)
        if fmt == "P" or not es:
            return Ptr(buf, bo, fmt, ro)
        if bo % es == 0 and bo // es == 0:
            mv = buf.view(fmt)
            return mv.toreadonly() if ro or buf.ro else mv
        return Ptr(buf, bo, fmt, ro)

    def neg(self, p: object, i: int, write: int = 0) -> int:
        """Negative index on a raw memoryview. A Ptr checks ``o + i`` itself."""
        if isinstance(p, Ptr):
            return int(i)
        side = "write" if int(write) else "read"
        self.fail(f"out-of-bounds {side} before the block")
        raise AssertionError

    def _rd_p(self, p: Ptr, i: int) -> int:
        buf = self._check_buf(p)
        es = p.es or 8
        bo = p.bo + i * es
        if self.asan and (bo < 0 or bo + es > buf.size):
            side = "before" if bo < 0 else "after"
            self.fail(f"out-of-bounds read {side} the block")
        return buf.ptrs.get(bo, 0)  # type: ignore[return-value]

    def _wr_p(self, p: Ptr, i: int, v: object) -> None:
        buf = self._check_buf(p)
        es = p.es or 8
        bo = p.bo + i * es
        if self.asan and (bo < 0 or bo + es > buf.size):
            side = "before" if bo < 0 else "after"
            self.fail(f"out-of-bounds write {side} the block")
        buf.ptrs[bo] = v

    def bf_rd(self, p: object, byte_off: int, bit_off: int, width: int, signed: int) -> int:
        nbytes = (bit_off + width + 7) // 8
        buf, bo = self._buf_of(p)
        if buf.freed:
            self.fail("use-after-free")
        start = bo + byte_off
        if start < 0 or start + nbytes > buf.size:
            self.fail("out-of-bounds bitfield read")
        raw = int.from_bytes(buf.raw[start : start + nbytes], "little")
        val = (raw >> bit_off) & ((1 << width) - 1)
        if signed and (val & (1 << (width - 1))):
            val -= 1 << width
        return val

    def bf_wr(self, p: object, byte_off: int, bit_off: int, width: int, signed: int, v: int) -> int:
        nbytes = (bit_off + width + 7) // 8
        buf, bo = self._buf_of(p)
        if buf.freed:
            self.fail("use-after-free")
        if buf.ro or self._meta(p)[1]:
            self.fail("write to read-only memory")
        start = bo + byte_off
        if start < 0 or start + nbytes > buf.size:
            self.fail("out-of-bounds bitfield write")
        mask = ((1 << width) - 1) << bit_off
        iv = int(v)
        bits = iv & ((1 << width) - 1)
        cur = int.from_bytes(buf.raw[start : start + nbytes], "little")
        nxt = (cur & ~mask) | (bits << bit_off)
        buf.raw[start : start + nbytes] = nxt.to_bytes(nbytes, "little")
        if signed and (bits & (1 << (width - 1))):
            return bits - (1 << width)
        return bits

    def rd(self, p: object, i: int) -> int:
        i = int(i)
        if isinstance(p, memoryview):
            if self.asan and i < 0:
                self.fail("out-of-bounds read before the block")
            return int(p[i])
        if isinstance(p, Ptr):
            got = p[i]
            return got if p.fmt == "P" else int(got)
        if p == 0 or p is None:
            self.fail("null pointer dereference")
        self.fail("not a pointer")
        raise AssertionError

    def wr(self, p: object, i: int, v: object) -> object:
        i = int(i)
        if isinstance(p, memoryview):
            if self.asan and i < 0:
                self.fail("out-of-bounds write before the block")
            if p.format in ("f", "d"):
                p[i] = v
            else:
                p[i] = int(v)
            return v
        if isinstance(p, Ptr):
            if p.fmt in ("f", "d", "P"):
                p[i] = v
            else:
                p[i] = int(v)
            return v
        if p == 0 or p is None:
            self.fail("null pointer dereference")
        self.fail("not a pointer")
        raise AssertionError

    def _asan_touch(self, p: Ptr, i: int, write: bool) -> None:
        self._check_buf(p)
        if write and p.ro:
            self.fail("write to read-only memory")
        b0 = p.bo + i * p.es
        if b0 < 0 or b0 + p.es > p.buf.size:
            side = "before" if b0 < 0 else "after"
            self.fail(f"out-of-bounds {('write' if write else 'read')} {side} the block")

    def slot(self, fmt: str, v: int = 0) -> object:
        es = FMTSZ[fmt]
        buf = Buf(es, line=self.line, tag="slot")
        self.live[id(buf.raw)] = buf
        if fmt == "P":
            p = Ptr(buf, 0, fmt, False)
            buf.ptrs[0] = v
            return p
        mv = self._make(buf, 0, fmt, False)
        if fmt in ("f", "d"):
            mv[0] = v  # type: ignore[index]
        else:
            mv[0] = int(v)  # type: ignore[index]
        return mv

    def arr(self, n: int, fmt: str) -> object:
        n = int(n)
        if n < 0:
            self.fail("negative array length")
        es = FMTSZ[fmt]
        buf = Buf(n * es, line=self.line, tag="array")
        self.live[id(buf.raw)] = buf
        return self._make(buf, 0, fmt, False)

    def cstr(self, data: bytes) -> object:
        if not data.endswith(b"\x00"):
            data = data + b"\x00"
        buf = Buf(len(data), ro=True, line=self.line, tag="string")
        buf.raw[: len(data)] = data
        buf.size = len(data)
        self.live[id(buf.raw)] = buf
        return self._make(buf, 0, "b", True)

    def _note_line(self, line: int | None) -> None:
        if line:
            self.line = int(line)

    def malloc(self, n: int, line: int = 0) -> object:
        n = int(n)
        self._note_line(line)
        if n < 0:
            self.fail("malloc of negative size")
        buf = Buf(n, line=self.line, tag="malloc")
        self.live[id(buf.raw)] = buf
        return self._make(buf, 0, "B", False)

    def calloc(self, n: int, sz: int, line: int = 0) -> object:
        self._note_line(line)
        return self.malloc(int(n) * int(sz), line)

    def realloc(self, p: object, n: int, line: int = 0) -> object:
        n = int(n)
        self._note_line(line)
        if p == 0 or p is None:
            return self.malloc(n, line)
        if not self._is_mem(p):
            self.fail("invalid realloc")
        buf, bo = self._buf_of(p)
        if bo != 0:
            self.fail("invalid realloc")
        if buf.freed or id(buf.raw) not in self.live:
            self.fail("realloc of freed pointer")
        nb = self.malloc(n, line)
        m = min(buf.size, n)
        if m:
            nb_buf, _ = self._buf_of(nb)
            nb_buf.raw[:m] = buf.raw[:m]
        self.free(p, line)
        return nb

    def free(self, p: object, line: int = 0) -> int:
        self._note_line(line)
        if p == 0 or p is None:
            return 0
        if not self._is_mem(p):
            self.fail("free of non-pointer")
        if isinstance(p, memoryview):
            try:
                p.obj
            except ValueError:
                self.fail("double free")
        buf, bo = self._buf_of(p)
        if not self.asan:
            if buf.tag == "malloc" and not buf.freed:
                buf.freed = True
                self.live.pop(id(buf.raw), None)
            return 0
        if bo != 0:
            self.fail("invalid free of interior pointer")
        if buf.tag != "malloc":
            self.fail("free of non-heap pointer")
        if buf.freed or id(buf.raw) not in self.live:
            self.fail("double free")
        buf.freed = True
        self.live.pop(id(buf.raw), None)
        for mv in buf.views.values():
            mv.release()
        buf.views.clear()
        return 0

    def leaks(self) -> str:
        if not self.asan:
            return ""
        items = [b for b in self.live.values() if b.tag == "malloc" and not b.freed]
        if not items:
            return ""
        tot = sum(b.size for b in items)
        parts = [f"line {b.line} ({b.size} B)" for b in items[:16]]
        if len(items) > 16:
            parts.append(f"... +{len(items) - 16} more")
        return f"leaked {len(items)} block(s), {tot} byte(s): " + ", ".join(parts)

    def cast(self, p: object, fmt: str) -> object:
        if p == 0 or p is None:
            return 0
        if not self._is_mem(p):
            self.fail("cast of non-pointer")
        buf, bo = self._buf_of(p)
        _, ro = self._meta(p)
        return self._make(buf, bo, fmt, ro)

    def padd(self, p: object, k: int, fmt: str | None = None) -> object:
        if p == 0 or p is None:
            self.fail("null pointer arithmetic")
        if not self._is_mem(p):
            self.fail("not a pointer")
        buf, bo = self._buf_of(p)
        pfmt, ro = self._meta(p)
        use = fmt or pfmt
        if isinstance(use, int):
            return self._make(buf, bo + int(k) * int(use), "B", ro)
        es = FMTSZ[use]
        return self._make(buf, bo + int(k) * es, use, ro)

    def psub(self, a: object, b: object) -> int:
        if not self._is_mem(a) or not self._is_mem(b):
            self.fail("pointer subtraction of non-pointers")
        ba, oa = self._buf_of(a)
        bb, ob = self._buf_of(b)
        if ba.raw is not bb.raw:
            self.fail("pointer subtraction of different objects")
        fa, _ = self._meta(a)
        es = FMTSZ[fa]
        return (oa - ob) // es

    def peq(self, a: object, b: object) -> int:
        if (a == 0 or a is None) and (b == 0 or b is None):
            return 1
        if a == 0 or a is None or b == 0 or b is None:
            return 0
        if not self._is_mem(a) or not self._is_mem(b):
            # Function pointers are Python callables, not memory. Same object
            # means the same function; a pointer and a non-pointer are not equal.
            if not self._is_mem(a) and not self._is_mem(b):
                return 1 if a is b else 0
            return 0
        ba, oa = self._buf_of(a)
        bb, ob = self._buf_of(b)
        return 1 if ba.raw is bb.raw and oa == ob else 0

    def pcmp(self, op: str, a: object, b: object) -> int:
        """Relational compare of two pointers, by byte offset in one block.

        Different objects are undefined in C. With ASan that is a runtime
        error; without it, the order of the two blocks is fixed for the run.
        """
        def loc(p: object) -> tuple[Buf | None, int]:
            if p == 0 or p is None:
                return None, 0
            if not self._is_mem(p):
                self.fail("pointer comparison of non-pointer")
            return self._buf_of(p)

        ba, oa = loc(a)
        bb, ob = loc(b)
        if ba is None or bb is None or ba.raw is not bb.raw:
            if self.asan:
                self.fail("pointer comparison of different objects")
            ka = -1 if ba is None else id(ba.raw)
            kb = -1 if bb is None else id(bb.raw)
            diff = (oa - ob) if ka == kb else (-1 if ka < kb else 1)
        else:
            diff = oa - ob
        if op == "<":
            return 1 if diff < 0 else 0
        if op == ">":
            return 1 if diff > 0 else 0
        if op == "<=":
            return 1 if diff <= 0 else 0
        if op == ">=":
            return 1 if diff >= 0 else 0
        self.fail("bad pointer comparison")
        raise AssertionError

    def pstore(self, base: object, off: int, ptr: object) -> int:
        """Store a pointer into a byte block. The id is little-endian so memcpy keeps it."""
        buf, bo = self._pair(base)
        at = bo + int(off)
        if at < 0 or at + 8 > buf.size:
            self.fail("out-of-bounds write " + ("before" if at < 0 else "after") + " the block")
        if ptr == 0 or ptr is None:
            idx = 0
        else:
            self.refs.append(ptr)
            idx = len(self.refs) - 1
        buf.raw[at : at + 8] = idx.to_bytes(8, "little")
        return idx

    def pload(self, base: object, off: int) -> object:
        buf, bo = self._pair(base)
        at = bo + int(off)
        if at < 0 or at + 8 > buf.size:
            self.fail("out-of-bounds read " + ("before" if at < 0 else "after") + " the block")
        idx = int.from_bytes(buf.raw[at : at + 8], "little")
        if idx == 0:
            return 0
        if idx >= len(self.refs):
            self.fail("dangling pointer")
        return self.refs[idx]

    def qsort(self, base: object, nmemb: int, size: int, compar: object) -> int:
        """C qsort. Elements are raw bytes of `size`; the comparator is a C function."""
        n = int(nmemb)
        sz = int(size)
        if n <= 1 or sz <= 0 or compar is None or compar == 0:
            return 0
        buf, bo = self._pair(base)
        if bo < 0 or bo + n * sz > buf.size:
            self.fail("qsort out of bounds")

        def cmp(i: int, j: int) -> int:
            return int(compar(self.padd(base, i * sz, "B"), self.padd(base, j * sz, "B")))  # type: ignore[operator]

        order = sorted(range(n), key=cmp_to_key(cmp))
        chunks = [bytes(buf.raw[bo + i * sz : bo + (i + 1) * sz]) for i in order]
        for i, chunk in enumerate(chunks):
            buf.raw[bo + i * sz : bo + (i + 1) * sz] = chunk
        return 0

    # --- bytes / strings ---------------------------------------------------

    def _pair(self, p: object) -> tuple[Buf, int]:
        if p == 0 or p is None:
            self.fail("null pointer")
        buf, bo = self._buf_of(p)
        if isinstance(p, Ptr):
            self._check_buf(p)
        elif buf.freed or (self.asan and buf.tag == "malloc" and id(buf.raw) not in self.live):
            self.fail("use-after-free")
        return buf, bo

    def memcpy(self, dst: object, src: object, n: int) -> object:
        n = int(n)
        if n <= 0:
            return dst
        db, do = self._pair(dst)
        sb, so = self._pair(src)
        if self._meta(dst)[1]:
            self.fail("write to read-only memory")
        if do < 0 or so < 0 or do + n > db.size or so + n > sb.size:
            self.fail("memcpy out of bounds")
        db.raw[do : do + n] = sb.raw[so : so + n]
        return dst

    def memmove(self, dst: object, src: object, n: int) -> object:
        n = int(n)
        if n <= 0:
            return dst
        db, do = self._pair(dst)
        sb, so = self._pair(src)
        if self._meta(dst)[1]:
            self.fail("write to read-only memory")
        if do < 0 or so < 0 or do + n > db.size or so + n > sb.size:
            self.fail("memmove out of bounds")
        db.raw[do : do + n] = bytes(sb.raw[so : so + n])
        return dst

    def memset(self, dst: object, c: int, n: int) -> object:
        n = int(n)
        if n <= 0:
            return dst
        db, do = self._pair(dst)
        if self._meta(dst)[1]:
            self.fail("write to read-only memory")
        if do < 0 or do + n > db.size:
            self.fail("memset out of bounds")
        db.raw[do : do + n] = bytes([int(c) & 255]) * n
        return dst

    def memcmp(self, a: object, b: object, n: int) -> int:
        n = int(n)
        if n <= 0:
            return 0
        ab, ao = self._pair(a)
        bb, bo = self._pair(b)
        if ao < 0 or bo < 0 or ao + n > ab.size or bo + n > bb.size:
            self.fail("memcmp out of bounds")
        for i in range(n):
            d = ab.raw[ao + i] - bb.raw[bo + i]
            if d:
                return d
        return 0

    def _walk(self, p: object) -> bytes:
        buf, bo = self._pair(p)
        if bo < 0 or bo >= buf.size:
            self.fail("string pointer out of bounds")
        end = buf.raw.find(0, bo, buf.size)
        if end < 0:
            self.fail("missing NUL terminator")
        return bytes(buf.raw[bo:end])

    def strlen(self, p: object) -> int:
        if not self._is_mem(p):
            self.fail("strlen of non-pointer")
        return len(self._walk(p))

    def strcmp(self, a: object, b: object) -> int:
        if not self._is_mem(a) or not self._is_mem(b):
            self.fail("strcmp of non-pointer")
        aa, bb = self._walk(a), self._walk(b)
        if aa < bb:
            return -1
        if aa > bb:
            return 1
        return 0

    def strncmp(self, a: object, b: object, n: int) -> int:
        n = int(n)
        if not self._is_mem(a) or not self._is_mem(b):
            self.fail("strncmp of non-pointer")
        aa, bb = self._walk(a)[:n], self._walk(b)[:n]
        # compare at most n chars, stopping at NUL — _walk already stops at NUL
        # If the string is longer than n, slice. If shorter, the NUL ended it.
        # Correct strncmp also stops at n even if no NUL yet. Re-read raw.
        ab, ao = self._pair(a)
        bbv, bo = self._pair(b)
        for i in range(n):
            if ao + i >= ab.size or bo + i >= bbv.size:
                self.fail("strncmp out of bounds")
            ca, cb = ab.raw[ao + i], bbv.raw[bo + i]
            if ca != cb or ca == 0:
                return int(ca) - int(cb)
        return 0

    def strcpy(self, dst: object, src: object) -> object:
        if not self._is_mem(src):
            self.fail("strcpy of non-pointer")
        data = self._walk(src) + b"\x00"
        return self.memcpy(dst, self._tmp_bytes(data), len(data))

    def _tmp_bytes(self, data: bytes) -> object:
        buf = Buf(len(data), line=self.line, tag="tmp")
        buf.raw[: len(data)] = data
        self.live[id(buf.raw)] = buf
        return self._make(buf, 0, "B", True)

    def strncpy(self, dst: object, src: object, n: int) -> object:
        n = int(n)
        if not self._is_mem(src):
            self.fail("strncpy of non-pointer")
        raw = self._walk(src)
        if len(raw) >= n:
            blob = raw[:n]
        else:
            blob = raw + b"\x00" * (n - len(raw))
        return self.memcpy(dst, self._tmp_bytes(blob), n)

    def strcat(self, dst: object, src: object) -> object:
        if not self._is_mem(dst) or not self._is_mem(src):
            self.fail("strcat of non-pointer")
        n = self.strlen(dst)
        tail = self.padd(dst, n, "b")
        self.strcpy(tail, src)
        return dst

    def strchr(self, s: object, c: int) -> object:
        if not self._is_mem(s):
            self.fail("strchr of non-pointer")
        c = int(c) & 255
        buf, bo = self._pair(s)
        fmt, ro = self._meta(s)
        i = bo
        while i < buf.size:
            if buf.raw[i] == c:
                return self._make(buf, i, fmt, ro)
            if buf.raw[i] == 0:
                return 0
            i += 1
        self.fail("strchr walked off the block")
        return 0

    def strstr(self, h: object, n: object) -> object:
        if not self._is_mem(h) or not self._is_mem(n):
            self.fail("strstr of non-pointer")
        hay, ndl = self._walk(h), self._walk(n)
        if ndl == b"":
            return h
        i = hay.find(ndl)
        if i < 0:
            return 0
        fmt, _ = self._meta(h)
        return self.padd(h, i, fmt)

    def atoi(self, p: object) -> int:
        if not self._is_mem(p):
            self.fail("atoi of non-pointer")
        buf, i = self._pair(p)
        while i < buf.size and buf.raw[i] in (32, 9, 10, 13, 11, 12):
            i += 1
        if i >= buf.size:
            return 0
        sign = 1
        if buf.raw[i] == 45:
            sign = -1
            i += 1
        elif buf.raw[i] == 43:
            i += 1
        v = 0
        while i < buf.size and 48 <= buf.raw[i] <= 57:
            v = v * 10 + (buf.raw[i] - 48)
            i += 1
        return sign * v

    def fdiv(self, a: object, b: object) -> float:
        """C floating division. Python raises on 1.0/0.0; C yields inf or nan."""
        try:
            return a / b  # type: ignore[operator]
        except ZeroDivisionError:
            fa = float(a)  # type: ignore[arg-type]
            fb = float(b)  # type: ignore[arg-type]
            if fa != fa or fb != fb or fa == 0.0:
                return math.nan
            return math.copysign(math.inf, fa * math.copysign(1.0, fb))

    def select_f32(self, backend: str = 'auto'):
        return select_f32(backend)

    def m_sqrt(self, x: object) -> float:
        return self._libm1(math.sqrt, x, "sqrt")

    def m_sin(self, x: object) -> float:
        return self._libm1(math.sin, x, "sin")

    def m_cos(self, x: object) -> float:
        return self._libm1(math.cos, x, "cos")

    def m_tan(self, x: object) -> float:
        return self._libm1(math.tan, x, "tan")

    def m_atan(self, x: object) -> float:
        return self._libm1(math.atan, x, "atan")

    def m_atan2(self, y: object, x: object) -> float:
        return self._libm2(math.atan2, y, x, "atan2")

    def m_exp(self, x: object) -> float:
        return self._libm1(math.exp, x, "exp")

    def m_log(self, x: object) -> float:
        return self._libm1(math.log, x, "log")

    def m_pow(self, x: object, y: object) -> float:
        return self._libm2(math.pow, x, y, "pow")

    def m_floor(self, x: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf):
            return xf
        return float(math.floor(xf))

    def m_ceil(self, x: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf):
            return xf
        return float(math.ceil(xf))

    def m_fabs(self, x: object) -> float:
        return math.fabs(float(x))  # type: ignore[arg-type]

    def m_fmod(self, x: object, y: object) -> float:
        return self._libm2(math.fmod, x, y, "fmod")

    def m_asin(self, x: object) -> float:
        return self._libm1(math.asin, x, "asin")

    def m_acos(self, x: object) -> float:
        return self._libm1(math.acos, x, "acos")

    def m_sinh(self, x: object) -> float:
        return self._libm1(math.sinh, x, "sinh")

    def m_cosh(self, x: object) -> float:
        return self._libm1(math.cosh, x, "cosh")

    def m_tanh(self, x: object) -> float:
        return self._libm1(math.tanh, x, "tanh")

    def m_log10(self, x: object) -> float:
        return self._libm1(math.log10, x, "log10")

    def m_log2(self, x: object) -> float:
        return self._libm1(math.log2, x, "log2")

    def m_exp2(self, x: object) -> float:
        fn = getattr(math, "exp2", None)
        if fn is not None:
            return self._libm1(fn, x, "exp2")
        return self._libm2(math.pow, 2.0, x, "exp2")

    def m_cbrt(self, x: object) -> float:
        """libm cbrt. Python 3.11+ has math.cbrt; 3.10 calls the same symbol."""
        xf = float(x)  # type: ignore[arg-type]
        fn = getattr(math, "cbrt", None)
        if fn is not None:
            return fn(xf)
        return _cbrt_libm(xf)

    def m_hypot(self, x: object, y: object) -> float:
        return self._libm2(math.hypot, x, y, "hypot")

    def m_round(self, x: object) -> float:
        """C round: half away from zero, not Python's banker's round."""
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf) or abs(xf) >= 2.0**52:
            return xf
        if xf >= 0.0:
            return float(math.floor(xf + 0.5))
        return float(math.ceil(xf - 0.5))

    def m_trunc(self, x: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf) or abs(xf) >= 2.0**52:
            return xf
        return float(math.trunc(xf))

    def m_modf(self, x: object, ip: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf:
            self.wr(ip, 0, xf)
            return xf
        if math.isinf(xf):
            self.wr(ip, 0, xf)
            return math.copysign(0.0, xf)
        frac, integ = math.modf(xf)
        self.wr(ip, 0, integ)
        return frac

    def m_frexp(self, x: object, exp: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf) or xf == 0.0:
            self.wr(exp, 0, 0)
            return xf
        mant, e = math.frexp(xf)
        self.wr(exp, 0, int(e))
        return mant

    def m_ldexp(self, x: object, exp: object) -> float:
        xf = float(x)  # type: ignore[arg-type]
        try:
            return math.ldexp(xf, int(exp))  # type: ignore[arg-type]
        except OverflowError:
            return math.copysign(math.inf, xf)
        except ValueError:
            return math.nan

    def m_fmin(self, x: object, y: object) -> float:
        return self._fminmax(x, y, False)

    def m_fmax(self, x: object, y: object) -> float:
        return self._fminmax(x, y, True)

    def m_isnan(self, x: object) -> int:
        return 1 if math.isnan(float(x)) else 0  # type: ignore[arg-type]

    def m_isinf(self, x: object) -> int:
        return 1 if math.isinf(float(x)) else 0  # type: ignore[arg-type]

    def _libm1(self, fn: object, x: object, kind: str) -> float:
        xf = float(x)  # type: ignore[arg-type]
        try:
            return fn(xf)  # type: ignore[operator]
        except OverflowError:
            if kind == "sinh":
                return math.copysign(math.inf, xf)
            return math.inf
        except (ValueError, ZeroDivisionError):
            if kind in ("log", "log10", "log2") and xf == 0.0:
                return -math.inf
            return math.nan

    def _libm2(self, fn: object, a: object, b: object, kind: str) -> float:
        af = float(a)  # type: ignore[arg-type]
        bf = float(b)  # type: ignore[arg-type]
        try:
            return fn(af, bf)  # type: ignore[operator]
        except OverflowError:
            if kind == "pow" and af < 0.0 and self._odd_int(bf):
                return -math.inf
            return math.inf
        except (ValueError, ZeroDivisionError):
            if kind == "pow" and af == 0.0 and bf < 0.0 and bf == bf and not math.isinf(bf):
                if math.copysign(1.0, af) < 0.0 and self._odd_int(bf):
                    return -math.inf
                return math.inf
            return math.nan

    def _odd_int(self, y: float) -> bool:
        if y != y or math.isinf(y) or y != math.trunc(y):
            return False
        if abs(y) >= 2.0**53:
            return False
        return int(abs(y)) & 1 == 1

    def _fminmax(self, x: object, y: object, want_max: bool) -> float:
        a = float(x)  # type: ignore[arg-type]
        b = float(y)  # type: ignore[arg-type]
        if a != a:
            return b
        if b != b:
            return a
        if want_max:
            return a if a > b else b
        return a if a < b else b


    # --- stdio -------------------------------------------------------------

    def _read_fmt(self, fmt: object) -> bytes:
        if isinstance(fmt, str):
            return fmt.encode("latin1")
        if isinstance(fmt, (bytes, bytearray)):
            return bytes(fmt)
        if self._is_mem(fmt):
            return self._walk(fmt)
        self.fail("bad format string")
        return b""

    def _arg_int(self, a: object) -> int:
        if self._is_mem(a):
            self.fail("integer format given a pointer")
        return int(a)  # type: ignore[arg-type]

    def format(self, fmt: object, args: tuple) -> bytes:
        raw = self._read_fmt(fmt)
        out = bytearray()
        i = 0
        ai = 0
        n = len(raw)
        while i < n:
            if raw[i] != 37 or i + 1 >= n:
                out.append(raw[i])
                i += 1
                continue
            i += 1
            if raw[i] == 37:
                out.append(37)
                i += 1
                continue
            flags = set()
            while i < n and raw[i] in b"-+ #0":
                flags.add(chr(raw[i]))
                i += 1
            width = -1
            if i < n and raw[i] == 42:
                width = self._arg_int(args[ai])
                ai += 1
                i += 1
            else:
                w = 0
                saw = False
                while i < n and 48 <= raw[i] <= 57:
                    w = w * 10 + raw[i] - 48
                    i += 1
                    saw = True
                if saw:
                    width = w
            prec = -1
            if i < n and raw[i] == 46:
                i += 1
                if i < n and raw[i] == 42:
                    prec = self._arg_int(args[ai])
                    ai += 1
                    i += 1
                else:
                    prec = 0
                    while i < n and 48 <= raw[i] <= 57:
                        prec = prec * 10 + raw[i] - 48
                        i += 1
            length = ""
            if i + 1 < n and raw[i : i + 2] in (b"hh", b"ll"):
                length = raw[i : i + 2].decode()
                i += 2
            elif i < n and raw[i] in b"hlz":
                length = chr(raw[i])
                i += 1
            if i >= n:
                self.fail("truncated format string")
            spec = chr(raw[i])
            i += 1
            if ai >= len(args) and spec != "%":
                self.fail(f"missing printf argument for %{spec}")
            piece = self._conv(spec, length, flags, width, prec, args[ai] if args else 0)
            if spec != "%":
                ai += 1
            out += piece
        return bytes(out)

    def _conv(self, spec: str, length: str, flags: set, width: int, prec: int, arg: object) -> bytes:
        if spec in ("d", "i"):
            bits = {"hh": 8, "h": 16, "": 32, "l": self.mlong, "ll": 64, "z": self.mlong}[length if length in ("hh", "h", "", "l", "ll", "z") else ""]
            v = self.fit_s(self._arg_int(arg), bits, {8: "signed char", 16: "short", 32: "int", 64: "long"}.get(bits, "int"))
            return self._pad_num(str(v), flags, width, signed=True)
        if spec in ("u", "x", "X", "o"):
            bits = {"hh": 8, "h": 16, "": 32, "l": self.mlong, "ll": 64, "z": self.mlong}.get(length, 32)
            v = self.settle(self._arg_int(arg), bits)
            base = {"u": 10, "o": 8, "x": 16, "X": 16}[spec]
            body = format(v, {10: "d", 8: "o", 16: "x"}[base])
            if spec == "X":
                body = body.upper()
            if "#" in flags and v != 0:
                body = {"o": "0", "x": "0x", "X": "0X"}.get(spec, "") + body
            return self._pad_num(body, flags, width, signed=False)
        if spec == "c":
            v = self._arg_int(arg) & 255
            return self._pad_raw(bytes([v]), flags, width)
        if spec == "s":
            if self._is_mem(arg):
                data = self._walk(arg)
            elif isinstance(arg, str):
                data = arg.encode("latin1")
            else:
                self.fail("%s expects a string")
                data = b""
            if prec >= 0:
                data = data[:prec]
            return self._pad_raw(data, flags, width)
        if spec == "p":
            if arg == 0 or arg is None:
                body = b"(nil)"
            elif self._is_mem(arg):
                buf, bo = self._buf_of(arg)
                body = ("0x%x" % (id(buf.raw) + bo)).encode()
            else:
                body = ("0x%x" % int(arg)).encode()  # type: ignore[arg-type]
            return self._pad_raw(body, flags, width)
        if spec in "feEgGaA":
            return self._conv_float(spec, flags, width, prec, arg)
        self.fail(f"unsupported format %{spec}")
        return b""

    def _conv_float(self, spec: str, flags: set, width: int, prec: int, arg: object) -> bytes:
        x = float(arg)  # type: ignore[arg-type]
        upper = spec in "FEGA"
        if x != x:
            body = "NAN" if upper else "nan"
            neg = False
        elif math.isinf(x):
            body = "INF" if upper else "inf"
            neg = x < 0
        else:
            neg = x < 0 or (x == 0.0 and math.copysign(1.0, x) < 0)
            ax = -x if neg else x
            if spec in "aA":
                # Default %a is the shortest exact hex, not 6 digits.
                body = self._hex_float(ax, prec, "#" in flags)
            else:
                if prec < 0:
                    prec = 6
                alt = "#" if "#" in flags else ""
                if spec in "fF":
                    body = format(ax, f"{alt}.{prec}f")
                elif spec in "eE":
                    body = format(ax, f"{alt}.{prec}e")
                else:
                    gp = 1 if prec == 0 else prec
                    body = format(ax, f"{alt}.{gp}g")
            if upper:
                body = body.upper()
        if neg:
            body = "-" + body
        return self._pad_num(body, flags, width, signed=True)

    def _hex_float(self, x: float, prec: int, alt: bool) -> str:
        """glibc %a. prec < 0 is the default (shortest exact, no trailing zeros).

        A given precision is hex digits after the point, rounded half away from
        zero. A carry may leave the leading digit as 2; it is not renormalized.
        """
        bits = struct.unpack("<Q", struct.pack("<d", float(x)))[0]
        bexp = (bits >> 52) & 0x7FF
        mant = bits & ((1 << 52) - 1)
        if bexp == 0 and mant == 0:
            exp = 0
            lead = 0
            raw = ""
        elif bexp == 0:
            exp = -1022
            lead = 0
            raw = f"{mant:013x}"
        else:
            exp = bexp - 1023
            lead = 1
            raw = f"{mant:013x}"
        if prec < 0:
            frac = raw.rstrip("0")
            if not frac:
                return f"0x{lead:x}.p{exp:+d}" if alt else f"0x{lead:x}p{exp:+d}"
            return f"0x{lead:x}.{frac}p{exp:+d}"
        if prec == 0:
            round_up = self._hex_round_up(raw, 0, lead, "")
            frac = ""
        elif len(raw) <= prec:
            round_up = False
            frac = raw + "0" * (prec - len(raw))
        else:
            frac = raw[:prec]
            round_up = self._hex_round_up(raw, prec, lead, frac)
        if round_up:
            if prec == 0:
                lead += 1
            else:
                n = int(frac, 16) + 1
                if n >= (1 << (4 * prec)):
                    lead += 1
                    frac = "0" * prec
                else:
                    frac = f"{n:0{prec}x}"
        if prec == 0:
            return f"0x{lead:x}.p{exp:+d}" if alt else f"0x{lead:x}p{exp:+d}"
        return f"0x{lead:x}.{frac}p{exp:+d}"

    def _hex_round_up(self, raw: str, prec: int, lead: int, frac: str) -> bool:
        """Round half to even on the kept hex digit. More than half always goes up."""
        if prec >= len(raw):
            return False
        digit = raw[prec]
        if digit < "8":
            return False
        if digit > "8" or any(c != "0" for c in raw[prec + 1 :]):
            return True
        if prec == 0:
            return (lead & 1) == 1
        return int(frac[-1], 16) & 1 == 1

    def _pad_num(self, body: str, flags: set, width: int, signed: bool) -> bytes:
        sign = ""
        if body.startswith("-"):
            sign = "-"
            body = body[1:]
        elif "+" in flags and signed:
            sign = "+"
        elif " " in flags and signed:
            sign = " "
        raw = (sign + body).encode()
        if width < 0 or len(raw) >= width:
            return raw
        pad = width - len(raw)
        if "-" in flags:
            return raw + b" " * pad
        if "0" in flags:
            return (sign + "0" * pad + body).encode() if sign else b"0" * pad + raw
        return b" " * pad + raw

    def _pad_raw(self, raw: bytes, flags: set, width: int) -> bytes:
        if width < 0 or len(raw) >= width:
            return raw
        pad = b" " * (width - len(raw))
        return raw + pad if "-" in flags else pad + raw

    def _write(self, dest: object, data: bytes) -> int:
        if dest is self.stdout or (isinstance(dest, FileObj) and dest.kind == "out"):
            self.out += data
            return len(data)
        if dest is self.stderr or (isinstance(dest, FileObj) and dest.kind == "err"):
            self.err += data
            return len(data)
        if isinstance(dest, FileObj) and dest.kind == "file" and dest.fh is not None:
            dest.fh.write(data)
            return len(data)
        self.fail("bad FILE*")
        return 0

    def printf(self, fmt: object, *args: object) -> int:
        return self._write(self.stdout, self.format(fmt, args))

    def fprintf(self, stream: object, fmt: object, *args: object) -> int:
        return self._write(stream, self.format(fmt, args))

    def sprintf(self, dst: object, fmt: object, *args: object) -> int:
        data = self.format(fmt, args) + b"\x00"
        self.memcpy(dst, self._tmp_bytes(data), len(data))
        return len(data) - 1

    def snprintf(self, dst: object, n: int, fmt: object, *args: object) -> int:
        data = self.format(fmt, args)
        n = int(n)
        if n <= 0:
            return len(data)
        take = data[: n - 1] + b"\x00"
        self.memcpy(dst, self._tmp_bytes(take), len(take))
        return len(data)

    def puts(self, s: object) -> int:
        if not self._is_mem(s):
            self.fail("puts of non-pointer")
        data = self._walk(s) + b"\n"
        self._write(self.stdout, data)
        return 0

    def putchar(self, c: int) -> int:
        b = int(c) & 255
        self._write(self.stdout, bytes([b]))
        return b

    def getchar(self) -> int:
        if self.ip < len(self.stdin):
            c = self.stdin[self.ip]
            self.ip += 1
            return c
        stream = self._stdin_stream
        if stream is None:
            return -1
        buf = self._stdin_buf
        pos = self._stdin_bpos
        if pos >= len(buf):
            # First touch pulls a chunk, not the whole pipe. A program that
            # never calls getchar does not block, and /dev/zero does not
            # get drained up front.
            buf = stream.read(65536)
            self._stdin_buf = buf if isinstance(buf, bytes) else bytes(buf)
            pos = 0
            if not self._stdin_buf:
                self._stdin_stream = None
                self._stdin_bpos = 0
                return -1
        c = self._stdin_buf[pos]
        self._stdin_bpos = pos + 1
        return c

    def mem_fault(self, exc: BaseException) -> str | None:
        """Map a bare memoryview failure back to a C runtime error."""
        if isinstance(exc, IndexError):
            # The view covers the logical block, so an IndexError is past the end.
            return "out-of-bounds access after the block"
        if isinstance(exc, ValueError) and "released memoryview" in str(exc):
            return "use-after-free"
        if isinstance(exc, AttributeError):
            text = str(exc)
            if "mv" in text or "base_i" in text or "ro" in text:
                return "null pointer dereference"
        if isinstance(exc, TypeError):
            text = str(exc)
            if "read-only" in text or "readonly" in text:
                return "write to read-only memory"
            if "not subscriptable" in text or "does not support item assignment" in text:
                return "null pointer dereference"
            if "NoneType" in text:
                return "not a pointer"
        return None

    def _set_errno(self, code: int) -> None:
        if self._errno_buf is None:
            self._errno_buf = Buf(4, line=0, tag="errno")
        struct.pack_into("<i", self._errno_buf.raw, 0, int(code))

    def _get_errno(self) -> int:
        if self._errno_buf is None:
            return 0
        return struct.unpack_from("<i", self._errno_buf.raw, 0)[0]

    def errno_loc(self) -> Ptr:
        if self._errno_buf is None:
            self._errno_buf = Buf(4, line=0, tag="errno")
        return Ptr(self._errno_buf, 0, "i")

    def fopen(self, path: object, mode: object) -> object:
        if not self._is_mem(path) or not self._is_mem(mode):
            self.fail("fopen expects strings")
        p = self._walk(path).decode("latin1")
        m = self._walk(mode).decode("latin1")
        if "b" not in m:
            m += "b"
        try:
            fh = open(p, m)
        except OSError as exc:
            self._set_errno(exc.errno or 2)
            return 0
        obj = FileObj("file", fh)
        self.files.append(obj)
        return obj

    def fclose(self, f: object) -> int:
        if isinstance(f, FileObj) and f.fh is not None:
            f.fh.close()
            f.fh = None
            return 0
        return -1

    def fflush(self, f: object) -> int:
        if f == 0 or f is None:
            for fo in self.files:
                if fo.fh is not None:
                    try:
                        fo.fh.flush()
                    except OSError:
                        pass
            return 0
        if isinstance(f, FileObj):
            if f.fh is not None:
                try:
                    f.fh.flush()
                except OSError as exc:
                    f.err = True
                    self._set_errno(exc.errno or 5)
                    return -1
            return 0
        return -1

    def fgetc(self, f: object) -> int:
        if not isinstance(f, FileObj):
            self.fail("fgetc of bad FILE")
        if f.pushback:
            return f.pushback.pop()
        if f.kind in ("in", "out"):
            c = self.getchar()
            if c < 0:
                f.eof = True
            return c
        if f.fh is None:
            self.fail("fgetc of bad FILE")
        b = f.fh.read(1)
        if not b:
            f.eof = True
            return -1
        return b[0]

    def ungetc(self, c: int, f: object) -> int:
        if not isinstance(f, FileObj):
            self.fail("ungetc of bad FILE")
        c = int(c)
        if c == -1:
            return -1
        f.eof = False
        b = c & 255
        f.pushback.append(b)
        return b

    def fgets(self, s: object, size: int, f: object) -> object:
        size = int(size)
        if size <= 0:
            return 0
        out = bytearray()
        while len(out) < size - 1:
            c = self.fgetc(f)
            if c < 0:
                break
            out.append(c)
            if c == 10:
                break
        if not out:
            return 0
        out.append(0)
        self.memcpy(s, self._tmp_bytes(bytes(out)), len(out))
        return s

    def fputs(self, s: object, f: object) -> int:
        if not self._is_mem(s):
            self.fail("fputs of non-pointer")
        self._write(f, self._walk(s))
        return 0

    def fseek(self, f: object, offset: int, whence: int) -> int:
        if not isinstance(f, FileObj) or f.fh is None:
            self._set_errno(9)
            return -1
        f.pushback.clear()
        f.eof = False
        try:
            f.fh.seek(int(offset), int(whence))
            return 0
        except OSError as exc:
            f.err = True
            self._set_errno(exc.errno or 22)
            return -1

    def ftell(self, f: object) -> int:
        if not isinstance(f, FileObj) or f.fh is None:
            self._set_errno(9)
            return -1
        try:
            return int(f.fh.tell()) - len(f.pushback)
        except OSError as exc:
            f.err = True
            self._set_errno(exc.errno or 22)
            return -1

    def rewind(self, f: object) -> int:
        if isinstance(f, FileObj):
            f.pushback.clear()
            f.eof = False
            f.err = False
            if f.fh is not None:
                f.fh.seek(0, 0)
        return 0

    def feof(self, f: object) -> int:
        if not isinstance(f, FileObj):
            return 0
        return 1 if f.eof else 0

    def ferror(self, f: object) -> int:
        if not isinstance(f, FileObj):
            return 0
        return 1 if f.err else 0

    def clearerr(self, f: object) -> int:
        if isinstance(f, FileObj):
            f.eof = False
            f.err = False
        return 0

    def perror(self, s: object) -> int:
        msg = os.strerror(self._get_errno()).encode("latin1", "replace")
        if s != 0 and s is not None and self._is_mem(s):
            prefix = self._walk(s)
            if prefix:
                self._write(self.stderr, prefix + b": " + msg + b"\n")
                return 0
        self._write(self.stderr, msg + b"\n")
        return 0

    def vprintf(self, fmt: object, ap: object) -> int:
        args = ap[0][ap[1]:] if isinstance(ap, list) else ()
        return self.printf(fmt, *args)

    def vfprintf(self, stream: object, fmt: object, ap: object) -> int:
        args = ap[0][ap[1]:] if isinstance(ap, list) else ()
        return self.fprintf(stream, fmt, *args)

    def vsprintf(self, dst: object, fmt: object, ap: object) -> int:
        args = ap[0][ap[1]:] if isinstance(ap, list) else ()
        return self.sprintf(dst, fmt, *args)

    def vsnprintf(self, dst: object, n: int, fmt: object, ap: object) -> int:
        args = ap[0][ap[1]:] if isinstance(ap, list) else ()
        return self.snprintf(dst, n, fmt, *args)

    def va_start(self, raw_args: tuple) -> list:
        return [raw_args, 0]

    def va_copy(self, src: object) -> list:
        if not isinstance(src, list) or len(src) < 2:
            self.fail("invalid va_list in va_copy")
        return [src[0], src[1]]

    def va_arg(self, ap: object) -> object:
        if not isinstance(ap, list) or len(ap) < 2:
            self.fail("invalid va_list in va_arg")
        args, idx = ap[0], ap[1]
        if idx >= len(args):
            self.fail("va_arg past end of variadic arguments")
        ap[1] = idx + 1
        return args[idx]

    def sscanf(self, src: object, fmt: object, *args: object) -> int:
        s = self._walk(src).decode("latin1")
        f = self._walk(fmt).decode("latin1")
        si = 0
        fi = 0
        ai = 0
        assigned = 0
        n_s = len(s)
        n_f = len(f)

        def _store_int(dst: object, val: int, length: str, unsigned: bool) -> None:
            if length == "hh":
                fc = "B" if unsigned else "b"
            elif length == "h":
                fc = "H" if unsigned else "h"
            elif length in ("l", "z"):
                fc = ("I" if unsigned else "i") if self.mlong == 32 else ("Q" if unsigned else "q")
            elif length == "ll":
                fc = "Q" if unsigned else "q"
            else:
                fc = "I" if unsigned else "i"
            bits = struct.calcsize("<" + fc) * 8
            if unsigned:
                val &= (1 << bits) - 1
            else:
                mask = (1 << bits) - 1
                val &= mask
                if val & (1 << (bits - 1)):
                    val -= 1 << bits
            buf, bo = self._pair(dst)
            struct.pack_into("<" + fc, buf.raw, bo, val)

        def _store_float(dst: object, val: float, length: str) -> None:
            fc = "d" if length in ("l", "L") else "f"
            buf, bo = self._pair(dst)
            struct.pack_into("<" + fc, buf.raw, bo, float(val))

        while fi < n_f:
            ch = f[fi]
            if ch.isspace():
                while fi < n_f and f[fi].isspace():
                    fi += 1
                while si < n_s and s[si].isspace():
                    si += 1
                continue
            if ch != "%":
                if si < n_s and s[si] == ch:
                    si += 1
                    fi += 1
                    continue
                break
            fi += 1
            if fi < n_f and f[fi] == "%":
                if si < n_s and s[si] == "%":
                    si += 1
                    fi += 1
                    continue
                break
            suppress = False
            if fi < n_f and f[fi] == "*":
                suppress = True
                fi += 1
            width = 0
            while fi < n_f and f[fi].isdigit():
                width = width * 10 + int(f[fi])
                fi += 1
            length = ""
            if fi < n_f and f[fi] in ("h", "l", "z", "L"):
                if f[fi] == "h" and fi + 1 < n_f and f[fi + 1] == "h":
                    length = "hh"
                    fi += 2
                elif f[fi] == "l" and fi + 1 < n_f and f[fi + 1] == "l":
                    length = "ll"
                    fi += 2
                else:
                    length = f[fi]
                    fi += 1
            if fi >= n_f:
                break
            spec = f[fi]
            fi += 1
            if spec == "n":
                if not suppress:
                    _store_int(args[ai], si, length, False)
                    ai += 1
                continue
            if spec == "c":
                cnt = width if width > 0 else 1
                if si + cnt > n_s:
                    return -1 if assigned == 0 else assigned
                chunk = s[si : si + cnt].encode("latin1")
                si += cnt
                if not suppress:
                    self.memcpy(args[ai], self._tmp_bytes(chunk), len(chunk))
                    ai += 1
                    assigned += 1
                continue
            if spec == "[":
                neg = False
                if fi < n_f and f[fi] == "^":
                    neg = True
                    fi += 1
                cset: set[str] = set()
                first = True
                while fi < n_f and (first or f[fi] != "]"):
                    first = False
                    if fi + 2 < n_f and f[fi + 1] == "-" and f[fi + 2] != "]":
                        for code in range(ord(f[fi]), ord(f[fi + 2]) + 1):
                            cset.add(chr(code))
                        fi += 3
                    else:
                        cset.add(f[fi])
                        fi += 1
                if fi < n_f and f[fi] == "]":
                    fi += 1
                if si >= n_s:
                    return -1 if assigned == 0 else assigned
                start = si
                lim = n_s if width == 0 else min(n_s, si + width)
                while si < lim and ((s[si] not in cset) if neg else (s[si] in cset)):
                    si += 1
                if si == start:
                    break
                if not suppress:
                    chunk = s[start:si].encode("latin1") + b"\x00"
                    self.memcpy(args[ai], self._tmp_bytes(chunk), len(chunk))
                    ai += 1
                    assigned += 1
                continue
            while si < n_s and s[si].isspace():
                si += 1
            if si >= n_s:
                return -1 if assigned == 0 else assigned
            lim = n_s if width == 0 else min(n_s, si + width)
            if spec == "s":
                start = si
                while si < lim and not s[si].isspace():
                    si += 1
                if si == start:
                    break
                if not suppress:
                    chunk = s[start:si].encode("latin1") + b"\x00"
                    self.memcpy(args[ai], self._tmp_bytes(chunk), len(chunk))
                    ai += 1
                    assigned += 1
                continue
            if spec in ("d", "i", "u", "o", "x", "X"):
                start = si
                sign = 1
                if si < lim and s[si] in "+-":
                    sign = -1 if s[si] == "-" else 1
                    si += 1
                base = {"d": 10, "u": 10, "o": 8, "x": 16, "X": 16, "i": 0}[spec]
                if base == 0:
                    if si + 1 < lim and s[si] == "0" and s[si + 1] in "xX":
                        base = 16
                        si += 2
                    elif si < lim and s[si] == "0":
                        base = 8
                    else:
                        base = 10
                elif base == 16 and si + 1 < lim and s[si] == "0" and s[si + 1] in "xX":
                    si += 2
                dstart = si
                while si < lim:
                    ch2 = s[si]
                    if ch2.isdigit():
                        dv = ord(ch2) - 48
                    elif "a" <= ch2 <= "z":
                        dv = ord(ch2) - 87
                    elif "A" <= ch2 <= "Z":
                        dv = ord(ch2) - 55
                    else:
                        break
                    if dv >= base:
                        break
                    si += 1
                if si == dstart:
                    si = start
                    break
                val = sign * int(s[dstart:si], base)
                if not suppress:
                    _store_int(args[ai], val, length, spec in ("u", "o", "x", "X"))
                    ai += 1
                    assigned += 1
                continue
            if spec in ("f", "F", "e", "E", "g", "G"):
                sub = s[si:lim]
                m = re.match(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan)", sub, re.I)
                if not m:
                    break
                si += m.end()
                if not suppress:
                    _store_float(args[ai], float(m.group(0)), length)
                    ai += 1
                    assigned += 1
                continue
            break
        return assigned

    def fputc(self, c: int, f: object) -> int:
        b = bytes([int(c) & 255])
        self._write(f, b)
        return b[0]

    def fread(self, ptr: object, size: int, nmemb: int, f: object) -> int:
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        if not isinstance(f, FileObj):
            self.fail("fread of bad FILE")
        out = bytearray()
        while f.pushback and len(out) < need:
            out.append(f.pushback.pop())
        rem = need - len(out)
        if rem > 0:
            if f.kind in ("in", "out"):
                for _ in range(rem):
                    c = self.getchar()
                    if c < 0:
                        f.eof = True
                        break
                    out.append(c)
            elif f.fh is not None:
                data = f.fh.read(rem)
                if len(data) < rem:
                    f.eof = True
                out.extend(data)
            else:
                self.fail("fread of bad FILE")
        if not out:
            return 0
        self.memcpy(ptr, self._tmp_bytes(bytes(out)), len(out))
        return len(out) // size if size else 0

    def fwrite(self, ptr: object, size: int, nmemb: int, f: object) -> int:
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        buf, bo = self._pair(ptr)
        if bo < 0 or bo + need > buf.size:
            self.fail("fwrite out of bounds")
        self._write(f, bytes(buf.raw[bo : bo + need]))
        return nmemb

    # --- misc --------------------------------------------------------------

    def cabs(self, v: int) -> int:
        v = int(v)
        if self.trap and v == -2147483648:
            self.fail("signed integer overflow")
        return -v if v < 0 else v

    def clabs(self, v: int) -> int:
        return self.cabs(v)

    def cexit(self, code: int) -> None:
        self.exited = int(code)
        raise SystemExit(int(code))

    def cabort(self) -> None:
        self.fail("abort")

    def crand(self) -> int:
        # Documented LCG, not glibc rand. Same sequence for a given srand seed.
        self.rng = (1103515245 * self.rng + 12345) & 0x7FFFFFFF
        return self.rng

    def csrand(self, seed: int) -> int:
        self.rng = int(seed) & 0xFFFFFFFF
        return 0

    def isdigit(self, c: int) -> int:
        return 1 if 48 <= (int(c) & 255) <= 57 else 0

    def isspace(self, c: int) -> int:
        return 1 if int(c) in (32, 9, 10, 11, 12, 13) else 0

    def isalpha(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if (65 <= ch <= 90 or 97 <= ch <= 122) else 0

    def isalnum(self, c: int) -> int:
        return 1 if self.isalpha(c) or self.isdigit(c) else 0

    def isupper(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if 65 <= ch <= 90 else 0

    def islower(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if 97 <= ch <= 122 else 0

    def tolower(self, c: int) -> int:
        ch = int(c)
        if 65 <= (ch & 255) <= 90:
            return ch + 32
        return ch

    def toupper(self, c: int) -> int:
        ch = int(c)
        if 97 <= (ch & 255) <= 122:
            return ch - 32
        return ch

    def isxdigit(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if (48 <= ch <= 57 or 65 <= ch <= 70 or 97 <= ch <= 102) else 0

    def isprint(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if 32 <= ch <= 126 else 0

    def isgraph(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if 33 <= ch <= 126 else 0

    def iscntrl(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if (ch < 32 or ch == 127) else 0

    def ispunct(self, c: int) -> int:
        return 1 if self.isgraph(c) and not self.isalnum(c) else 0

    def isblank(self, c: int) -> int:
        ch = int(c) & 255
        return 1 if ch in (32, 9) else 0

    def memchr(self, s: object, c: int, n: int) -> object:
        n = int(n)
        if n <= 0:
            return 0
        buf, bo = self._pair(s)
        if bo < 0 or bo + n > buf.size:
            self.fail("memchr out of bounds")
        target = int(c) & 255
        pos = buf.raw.find(bytes([target]), bo, bo + n)
        if pos < 0:
            return 0
        return Ptr(buf, pos, "B", buf.ro)

    def strrchr(self, s: object, c: int) -> object:
        data = self._walk(s)
        target = int(c) & 255
        if target == 0:
            return self.padd(s, len(data), 1)
        pos = data.rfind(bytes([target]))
        if pos < 0:
            return 0
        return self.padd(s, pos, 1)

    def strcspn(self, s: object, reject: object) -> int:
        ds = self._walk(s)
        dr = set(self._walk(reject))
        for i, b in enumerate(ds):
            if b in dr:
                return i
        return len(ds)

    def strspn(self, s: object, accept: object) -> int:
        ds = self._walk(s)
        da = set(self._walk(accept))
        for i, b in enumerate(ds):
            if b not in da:
                return i
        return len(ds)

    def strpbrk(self, s: object, accept: object) -> object:
        ds = self._walk(s)
        da = set(self._walk(accept))
        for i, b in enumerate(ds):
            if b in da:
                return self.padd(s, i, 1)
        return 0

    def strncat(self, dst: object, src: object, n: int) -> object:
        n = int(n)
        d = self._walk(dst)
        s = self._walk(src)[:n]
        tail = s + b"\x00"
        self.memcpy(self.padd(dst, len(d), 1), self._tmp_bytes(tail), len(tail))
        return dst

    def strdup(self, s: object, line: int = 0) -> object:
        data = self._walk(s) + b"\x00"
        p = self.malloc(len(data), line)
        self.memcpy(p, self._tmp_bytes(data), len(data))
        return p

    def strerror(self, errnum: int) -> object:
        errnum = int(errnum)
        hit = self._err_strs.get(errnum)
        if hit is not None:
            return hit
        try:
            msg = os.strerror(errnum).encode("latin1", "replace")
        except ValueError:
            msg = f"Unknown error {errnum}".encode("latin1")
        p = self.cstr(msg)
        self._err_strs[errnum] = p
        return p

    def _strto_int(self, nptr: object, endptr: object, base: int, bits: int, signed: bool) -> int:
        raw = self._walk(nptr).decode("latin1")
        base = int(base)
        i = 0
        n = len(raw)
        while i < n and raw[i] in " \t\n\r\v\f":
            i += 1
        sign = 1
        if i < n and raw[i] in "+-":
            sign = -1 if raw[i] == "-" else 1
            i += 1
        if base == 0:
            if i + 1 < n and raw[i] == "0" and raw[i + 1] in "xX":
                base = 16
                i += 2
            elif i < n and raw[i] == "0":
                base = 8
            else:
                base = 10
        elif base == 16 and i + 1 < n and raw[i] == "0" and raw[i + 1] in "xX":
            i += 2
        if base < 2 or base > 36:
            self._set_errno(22)
            if endptr != 0 and endptr is not None:
                self.wr(endptr, 0, nptr)
            return 0
        dstart = i
        val = 0
        while i < n:
            ch = raw[i]
            if "0" <= ch <= "9":
                dv = ord(ch) - 48
            elif "a" <= ch <= "z":
                dv = ord(ch) - 87
            elif "A" <= ch <= "Z":
                dv = ord(ch) - 55
            else:
                break
            if dv >= base:
                break
            val = val * base + dv
            i += 1
        if i == dstart:
            # Handle lone "0x" -> consumes "0", leaves "x"
            if base == 16 and dstart >= 2 and raw[dstart - 1] in "xX" and raw[dstart - 2] == "0":
                if endptr != 0 and endptr is not None:
                    self.wr(endptr, 0, self.padd(nptr, dstart - 1, 1))
                return 0
            if endptr != 0 and endptr is not None:
                self.wr(endptr, 0, nptr)
            return 0
        if endptr != 0 and endptr is not None:
            self.wr(endptr, 0, self.padd(nptr, i, 1))
        if signed:
            lo = -(1 << (bits - 1))
            hi = (1 << (bits - 1)) - 1
            res = sign * val
            if res < lo:
                self._set_errno(34)
                return lo
            if res > hi:
                self._set_errno(34)
                return hi
            return res
        umax = (1 << bits) - 1
        if val > umax:
            self._set_errno(34)
            return umax
        return (-val) & umax if sign < 0 else val

    def strtol(self, nptr: object, endptr: object, base: int) -> int:
        return self._strto_int(nptr, endptr, base, self.mlong, True)

    def strtoul(self, nptr: object, endptr: object, base: int) -> int:
        return self._strto_int(nptr, endptr, base, self.mlong, False)

    def strtoll(self, nptr: object, endptr: object, base: int) -> int:
        return self._strto_int(nptr, endptr, base, 64, True)

    def strtoull(self, nptr: object, endptr: object, base: int) -> int:
        return self._strto_int(nptr, endptr, base, 64, False)

    def strtod(self, nptr: object, endptr: object) -> float:
        raw = self._walk(nptr).decode("latin1")
        i = 0
        n = len(raw)
        while i < n and raw[i] in " \t\n\r\v\f":
            i += 1
        m = re.match(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan)", raw[i:], re.I)
        if not m:
            if endptr != 0 and endptr is not None:
                self.wr(endptr, 0, nptr)
            return 0.0
        end = i + m.end()
        if endptr != 0 and endptr is not None:
            self.wr(endptr, 0, self.padd(nptr, end, 1))
        val = float(m.group(0))
        if math.isinf(val) and not m.group(0).lower().lstrip("+-").startswith("inf"):
            self._set_errno(34)
        return val

    def atol(self, p: object) -> int:
        return self.strtol(p, 0, 10)

    def atoll(self, p: object) -> int:
        return self.strtoll(p, 0, 10)

    def atof(self, p: object) -> float:
        return self.strtod(p, 0)

    def cllabs(self, v: int) -> int:
        v = int(v)
        return -v if v < 0 else v

    def bsearch(self, key: object, base: object, nmemb: int, size: int, compar: object) -> object:
        nmemb, size = int(nmemb), int(size)
        lo, hi = 0, nmemb - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            elem = self.padd(base, mid * size, 1)
            cmp = int(compar(key, elem))  # type: ignore[operator]
            if cmp == 0:
                return elem
            if cmp < 0:
                hi = mid - 1
            else:
                lo = mid + 1
        return 0

    def getenv(self, name: object) -> object:
        k = self._walk(name).decode("latin1")
        val = os.environ.get(k)
        if val is None:
            return 0
        hit = self._env_cache.get(k)
        if hit is not None:
            return hit
        p = self.cstr(val.encode("latin1", "replace"))
        self._env_cache[k] = p
        return p

    def assert_fail(self, file: object, line: int, expr: object) -> None:
        fs = self._walk(file).decode("latin1") if self._is_mem(file) else str(file)
        es = self._walk(expr).decode("latin1") if self._is_mem(expr) else str(expr)
        self.file = fs
        self.line = int(line)
        self.fail(f"assertion failed: {es}")

    def make_argv(self) -> Ptr:
        strs = [self.cstr(a.encode("latin1", "replace")) for a in self._argv_strs]
        buf = Buf(8 * (len(strs) + 1), line=0, tag="argv")
        self.live[id(buf.raw)] = buf
        for i, s in enumerate(strs):
            buf.ptrs[i * 8] = s
        buf.ptrs[len(strs) * 8] = 0
        p = Ptr(buf, 0, "P", True)
        self._argv_ptr = p
        return p

    def close_files(self) -> None:
        for f in self.files:
            if f.fh is not None:
                try:
                    f.fh.close()
                except Exception:
                    pass
                f.fh = None

    def run_main(self, fn: object, argv: list[str] | None = None, nparams: int = 0) -> int:
        """Entry for `python3 out.py`. Does not reset heap: module init already ran."""
        import traceback

        self.out = bytearray()
        self.err = bytearray()
        self.exited = None
        self.stdin = b""
        self.ip = 0
        self._stdin_buf = b""
        self._stdin_bpos = 0
        self._stdin_stream = sys.stdin.buffer
        self._argv_strs = list(argv or ["prog"])
        try:
            if nparams >= 2:
                rc = fn(len(self._argv_strs), self.make_argv())  # type: ignore[operator]
            elif nparams == 1:
                rc = fn(len(self._argv_strs))  # type: ignore[operator]
            else:
                rc = fn()  # type: ignore[operator]
            rc = 0 if rc is None else int(rc)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except RTError as e:
            rc = 1
            self.err += (e.message + "\n").encode()
        except ZeroDivisionError as e:
            rc = 1
            file, line, func = self.locate_tb(e.__traceback__)
            self.err += f"{file}:{line}: in {func}(): runtime error: division by zero\n".encode()
        except ValueError as e:
            rc = 1
            fault = self.mem_fault(e)
            if fault:
                file, line, func = self.locate_tb(e.__traceback__)
                self.err += f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode()
            elif "shift" in str(e):
                file, line, func = self.locate_tb(e.__traceback__)
                self.err += f"{file}:{line}: in {func}(): runtime error: shift exponent out of range\n".encode()
            else:
                self.err += f"internal: {type(e).__name__}: {e}\n".encode()
                self.err += traceback.format_exc().encode()
        except (IndexError, AttributeError, TypeError) as e:
            fault = self.mem_fault(e)
            rc = 1
            if fault:
                file, line, func = self.locate_tb(e.__traceback__)
                self.err += f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode()
            else:
                self.err += f"internal: {type(e).__name__}: {e}\n".encode()
                self.err += traceback.format_exc().encode()
        except Exception as e:
            rc = 1
            self.err += f"internal: {type(e).__name__}: {e}\n".encode()
            self.err += traceback.format_exc().encode()
        finally:
            self.close_files()
        leaks = self.leaks()
        if leaks:
            self.err += (leaks + "\n").encode()
        if self.out:
            sys.stdout.buffer.write(self.out)
            sys.stdout.buffer.flush()
        if self.err:
            sys.stderr.buffer.write(self.err)
        return rc



_S_F32 = struct.Struct("<f")
_F32_PACK = _S_F32.pack
_F32_UNPACK = _S_F32.unpack


def _f32_round(v: float) -> float:
    try:
        return _F32_UNPACK(_F32_PACK(v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


class F32(float):
    """Pure-Python IEEE-754 binary32 scalar fallback when NumPy is unavailable."""

    def __new__(cls, v=0.0):
        return float.__new__(cls, _f32_round(float(v)))

    def __add__(self, other):
        if isinstance(other, F32):
            return F32(float(self) + float(other))
        if isinstance(other, int):
            return F32(float(self) + float(F32(other)))
        return float(self) + other

    def __radd__(self, other):
        if isinstance(other, int):
            return F32(float(F32(other)) + float(self))
        return other + float(self)

    def __sub__(self, other):
        if isinstance(other, F32):
            return F32(float(self) - float(other))
        if isinstance(other, int):
            return F32(float(self) - float(F32(other)))
        return float(self) - other

    def __rsub__(self, other):
        if isinstance(other, int):
            return F32(float(F32(other)) - float(self))
        return other - float(self)

    def __mul__(self, other):
        if isinstance(other, F32):
            return F32(float(self) * float(other))
        if isinstance(other, int):
            return F32(float(self) * float(F32(other)))
        return float(self) * other

    def __rmul__(self, other):
        if isinstance(other, int):
            return F32(float(F32(other)) * float(self))
        return other * float(self)

    def __truediv__(self, other):
        if isinstance(other, F32):
            a, b = float(self), float(other)
            if b == 0.0:
                if math.isnan(a) or a == 0.0:
                    return F32(math.nan)
                return F32(math.copysign(math.inf, a) * math.copysign(1.0, b))
            return F32(a / b)
        if isinstance(other, int):
            return self / F32(other)
        return float(self) / other

    def __rtruediv__(self, other):
        if isinstance(other, int):
            return F32(other) / self
        a, b = float(other), float(self)
        if b == 0.0:
            if math.isnan(a) or a == 0.0:
                return math.nan
            return math.copysign(math.inf, a) * math.copysign(1.0, b)
        return a / b

    def __neg__(self):
        return float.__new__(F32, -float(self))

    def __pos__(self):
        return self

    def __abs__(self):
        return float.__new__(F32, abs(float(self)))


def select_f32(backend: str = "auto"):
    """Select float32 implementation dynamically: NumPy (v2 or v1) -> pure-Python F32."""
    if backend == "auto":
        backend = os.environ.get("CPYAST_FLOAT_BACKEND", "auto")
    if backend == "struct":
        return F32
    try:
        import numpy as _np
        _np.seterr(all="ignore")
        return _np.float32
    except ImportError:
        return F32

def _cbrt_libm(x: float) -> float:
    """glibc cbrt for CPython 3.10, which has no math.cbrt. pow(x, 1/3) is not it."""
    global _LIBM_CBRT
    if _LIBM_CBRT is None:
        import ctypes
        import ctypes.util
        so = ctypes.CDLL(ctypes.util.find_library("m") or "libm.so.6")
        so.cbrt.argtypes = [ctypes.c_double]
        so.cbrt.restype = ctypes.c_double
        _LIBM_CBRT = so.cbrt
    return float(_LIBM_CBRT(x))


def install(rt: RT | None = None) -> RT:
    """One runtime per process, reused if cpyast_rt is already registered."""
    existing = sys.modules.get("cpyast_rt")
    if isinstance(existing, RT):
        return existing
    obj = rt or RT()
    sys.modules["cpyast_rt"] = obj
    return obj

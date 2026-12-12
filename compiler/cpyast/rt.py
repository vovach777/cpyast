"""Shared process runtime. Registered as sys.modules['cpyast_rt'].

Unified flat ABI (triplet: any-cpython-any-f64):
- --no-asan: pointers are 64-bit int byte offsets into a flat bytearray HEAP
  (exact-growth via extend(bytes(d)), 42-view type x shift registry on little-endian),
  NULL == 0, direct typed load/store via struct_ops() / view_ops() / mem_ops().
- --asan: pointers are tagged 64-bit ints (bid << 40) | ((off + 2^39) & 0xffffffffff)
  (24-bit bid / 40-bit signed offset), NULL == 0, per-block bytearray with bounds/UAF/RO/leak checks.
- Function pointers are int indices into _ftab (0 == NULL).
- FILE* and va_list are int handles (0 == NULL).
"""

from __future__ import annotations

import math
import struct
import os
import re
import sys
from functools import cmp_to_key

ABI_TRIPLET = "any-cpython-any-f64"
_LIBM_CBRT = None
_SHIFT = 40
_BIAS = 1 << (_SHIFT - 1)
_OMASK = (1 << _SHIFT) - 1
_HEAP_INIT = 16
_VIEW_SPECS = (
    ("B", 1), ("b", 1),
    ("H", 2), ("h", 2),
    ("I", 4), ("i", 4), ("f", 4),
    ("Q", 8), ("q", 8), ("d", 8),
)
_VIEW_WRITE_FMTS = ("B", "H", "I", "Q", "f", "d")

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
    "P": "<Q",
    "f": "<f",
    "d": "<d",
}

_S_b = struct.Struct("<b")
_S_h = struct.Struct("<h")
_S_H = struct.Struct("<H")
_S_i = struct.Struct("<i")
_S_I = struct.Struct("<I")
_S_q = struct.Struct("<q")
_S_Q = struct.Struct("<Q")
_S_f = struct.Struct("<f")
_S_d = struct.Struct("<d")


class Flow(Exception):
    """Structured break/continue. target is the loop id."""

    def __init__(self, kind: str, target: int):
        self.kind = kind
        self.target = target


class RTError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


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
    abi_triplet: str = ABI_TRIPLET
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
        if hasattr(self, "_view_casts"):
            self._release_views()
        if hasattr(self, "_bbase"):
            for bid in range(1, len(self._bbase)):
                self._release_blk_views(bid)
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
        # Flat heap (--no-asan): pure bytearray + shared 42-view registry (little-endian)
        self.HEAP: bytearray | None = None
        self._hcap = 0
        self._hpos = 16
        self._free_bins: dict[int, list[int]] = {}
        self._alloc_sz: dict[int, int] = {}
        self._views_enabled: bool = sys.byteorder == "little"
        self._view_base: memoryview | None = None
        self._view_slices: list[memoryview] = []
        self._view_casts: list[memoryview] = []
        self.views: dict[str, list[memoryview]] = {f: [] for f, _ in _VIEW_SPECS}
        if not asan:
            self._init_heap()
        # Tagged-block heap (--asan): bid 0 is NULL
        # kind: 1=malloc, 2=array/slot, 4=ro-string, 5=errno/argv/tmp
        self._blk: list[bytearray | None] = [None]
        self._blen: list[int] = [0]
        self._bkind: list[int] = [0]
        self._bline: list[int] = [0]
        self._bbase: list[memoryview | None] = [None]
        self._bslices: list[list[memoryview] | None] = [None]
        self._bcasts: list[list[memoryview] | None] = [None]
        self._bviews: list[dict[tuple[str, int], memoryview] | None] = [None]
        self._bv_r: dict[str, list[memoryview | None]] = {f: [None] for f, _ in _VIEW_SPECS}
        self._bv_w: dict[str, list[memoryview | None]] = {f: [None] for f in _VIEW_WRITE_FMTS}
        self._live: set[int] = set()
        # Function pointer table: 0 is NULL
        self._ftab: list[object] = [None]
        self._fmap: dict[object, int] = {}
        # FILE* handles: 0=NULL, 1=stdin, 2=stdout, 3=stderr, 4+=fopen
        self.cstdin = 1
        self.stdout = 2
        self.stderr = 3
        self._files: dict[int, FileObj] = {
            1: FileObj("in"),
            2: FileObj("out"),
            3: FileObj("err"),
        }
        self._next_fid = 4
        # va_list handles: 0=NULL, 1+=va_start/va_copy
        self._vas: dict[int, list] = {}
        self._next_va = 1
        self.file = "<input>"
        self.line = 1
        RT.current = self
        self.func = "main"
        self.exited: int | None = None
        self.rng = 1
        self._errno_ptr: int = 0
        self._env_cache: dict[str, int] = {}
        self._err_strs: dict[int, int] = {}
        self._argv_strs = list(argv or ["prog"])
        self._argv_ptr: int = 0

    def _release_views(self) -> None:
        for mv in self._view_casts:
            mv.release()
        self._view_casts.clear()
        for mv in self._view_slices:
            mv.release()
        self._view_slices.clear()
        if self._view_base is not None:
            self._view_base.release()
            self._view_base = None

    def _build_views(self) -> None:
        if not self._views_enabled or self.HEAP is None:
            return
        base = memoryview(self.HEAP)
        self._view_base = base
        n = len(self.HEAP)
        slices = self._view_slices
        casts = self._view_casts
        views = self.views
        for f, sz in _VIEW_SPECS:
            lst = views[f]
            lst.clear()
            for k in range(sz):
                end = k + ((n - k) // sz) * sz
                sl = base[k:end]
                slices.append(sl)
                cv = sl.cast(f)
                casts.append(cv)
                lst.append(cv)

    def _release_blk_views(self, bid: int) -> None:
        casts = self._bcasts[bid]
        if casts is not None:
            for mv in casts:
                mv.release()
            self._bcasts[bid] = None
        slices = self._bslices[bid]
        if slices is not None:
            for mv in slices:
                mv.release()
            self._bslices[bid] = None
        base = self._bbase[bid]
        if base is not None:
            base.release()
            self._bbase[bid] = None
        self._bviews[bid] = None

    def _get_blk_view(self, bid: int, fmt: str, shift: int, write: bool) -> memoryview:
        blk = self._blk[bid]
        if blk is None:
            self.fail("use-after-free")
        ro = self._bkind[bid] == 4
        if write and ro:
            self.fail("write to read-only memory")
        cache = self._bviews[bid]
        assert cache is not None
        key = (fmt, shift)
        mv = cache.get(key)
        if mv is None:
            base = self._bbase[bid]
            if base is None:
                base = memoryview(blk)
                self._bbase[bid] = base
            blen = self._blen[bid]
            sz = FMTSZ[fmt]
            end = shift + ((blen - shift) // sz) * sz if shift < blen else shift
            sl = base[shift:end]
            self._bslices[bid].append(sl)  # type: ignore[union-attr]
            mv = sl.cast(fmt)
            self._bcasts[bid].append(mv)  # type: ignore[union-attr]
            cache[key] = mv
            if shift == 0:
                self._bv_r[fmt][bid] = mv
                if not ro and fmt in self._bv_w:
                    self._bv_w[fmt][bid] = mv
        return mv

    def _init_heap(self) -> None:
        if self.HEAP is not None:
            return
        self.HEAP = bytearray(_HEAP_INIT)
        self._hcap = _HEAP_INIT
        self._hpos = 16
        self._build_views()

    def _grow(self, need: int) -> None:
        if self.HEAP is None:
            self._init_heap()
        if need <= self._hcap:
            return
        new_cap = max(need, self._hcap + (self._hcap >> 1))
        d = new_cap - self._hcap
        self._release_views()
        self.HEAP.extend(bytes(d))
        self._hcap = new_cap
        self._build_views()

    def view_ops(self) -> tuple | None:
        """Return (Vb, VB, Vh, VH, Vi, VI, Vq, VQ, Vf, Vd) lists updated in-place on _grow,
        or None on big-endian hosts."""
        if not self._views_enabled:
            return None
        self._init_heap()
        v = self.views
        return (v["b"], v["B"], v["h"], v["H"], v["i"], v["I"], v["q"], v["Q"], v["f"], v["d"])

    def reg_fn(self, fn: object) -> int:
        fid = self._fmap.get(fn)
        if fid is not None:
            return fid
        fid = len(self._ftab)
        self._ftab.append(fn)
        self._fmap[fn] = fid
        return fid

    def struct_ops(self) -> tuple:
        """Return (HEAP, unpack/pack C bound methods) for direct --no-asan access."""
        self._init_heap()
        return (
            self.HEAP,
            _S_b.unpack_from, _S_b.pack_into,
            _S_h.unpack_from, _S_h.pack_into,
            _S_H.unpack_from, _S_H.pack_into,
            _S_i.unpack_from, _S_i.pack_into,
            _S_I.unpack_from, _S_I.pack_into,
            _S_q.unpack_from, _S_q.pack_into,
            _S_Q.unpack_from, _S_Q.pack_into,
            _S_f.unpack_from, _S_f.pack_into,
            _S_d.unpack_from, _S_d.pack_into,
        )

    def mem_ops(self) -> tuple:
        """Return 20 direct load/store closures:
        (_rb, _wb, _rB, _wB, _rh, _wh, _rH, _wH, _ri, _wi, _rI, _wI,
         _rq, _wq, _rQ, _wQ, _rf, _wf, _rF, _wF)
        """
        u_b, p_b = _S_b.unpack_from, _S_b.pack_into
        u_h, p_h = _S_h.unpack_from, _S_h.pack_into
        u_H, p_H = _S_H.unpack_from, _S_H.pack_into
        u_i, p_i = _S_i.unpack_from, _S_i.pack_into
        u_I, p_I = _S_I.unpack_from, _S_I.pack_into
        u_q, p_q = _S_q.unpack_from, _S_q.pack_into
        u_Q, p_Q = _S_Q.unpack_from, _S_Q.pack_into
        u_f, p_f = _S_f.unpack_from, _S_f.pack_into
        u_d, p_d = _S_d.unpack_from, _S_d.pack_into

        if not self.asan:
            self._init_heap()
            H = self.HEAP

            def _rb(a: int) -> int:
                return u_b(H, a)[0]

            def _wb(a: int, v: int) -> int:
                p_b(H, a, v)
                return v

            def _rB(a: int) -> int:
                return H[a]

            def _wB(a: int, v: int) -> int:
                H[a] = v & 255
                return v

            def _rh(a: int) -> int:
                return u_h(H, a)[0]

            def _wh(a: int, v: int) -> int:
                p_h(H, a, v)
                return v

            def _rH(a: int) -> int:
                return u_H(H, a)[0]

            def _wH(a: int, v: int) -> int:
                p_H(H, a, v)
                return v

            def _ri(a: int) -> int:
                return u_i(H, a)[0]

            def _wi(a: int, v: int) -> int:
                p_i(H, a, v)
                return v

            def _rI(a: int) -> int:
                return u_I(H, a)[0]

            def _wI(a: int, v: int) -> int:
                p_I(H, a, v)
                return v

            def _rq(a: int) -> int:
                return u_q(H, a)[0]

            def _wq(a: int, v: int) -> int:
                p_q(H, a, v)
                return v

            def _rQ(a: int) -> int:
                return u_Q(H, a)[0]

            def _wQ(a: int, v: int) -> int:
                p_Q(H, a, v)
                return v

            def _rf(a: int) -> float:
                return u_f(H, a)[0]

            def _wf(a: int, v: float) -> float:
                p_f(H, a, v)
                return v

            def _rF(a: int) -> float:
                return u_d(H, a)[0]

            def _wF(a: int, v: float) -> float:
                p_d(H, a, v)
                return v

            return (
                _rb, _wb, _rB, _wB, _rh, _wh, _rH, _wH,
                _ri, _wi, _rI, _wI, _rq, _wq, _rQ, _wQ,
                _rf, _wf, _rF, _wF,
            )

        BLK = self._blk
        BLEN = self._blen
        BKIND = self._bkind
        fail = self.fail
        BIAS = _BIAS
        OMASK = _OMASK
        get_view = self._get_blk_view
        BV_R = self._bv_r
        BV_W = self._bv_w

        if self._views_enabled:
            def _mk_vr(fmt: str, sz: int, sh_bits: int):
                amask = sz - 1
                bv = BV_R[fmt]

                def _r(a: int):
                    bid = a >> _SHIFT
                    off = (a & OMASK) - BIAS
                    if bid <= 0 or off < 0:
                        if bid <= 0 or bid >= len(BLK):
                            fail("null pointer dereference" if a == 0 else "not a pointer")
                        if BLK[bid] is None:
                            fail("use-after-free")
                        fail("out-of-bounds read before the block")
                    k = off & amask
                    if k == 0:
                        try:
                            return bv[bid][off >> sh_bits]  # type: ignore[index]
                        except ValueError:
                            fail("use-after-free")
                        except IndexError:
                            if bid >= len(BLK):
                                fail("not a pointer")
                            fail("out-of-bounds read after the block")
                        except TypeError:
                            pass
                    if bid >= len(BLK):
                        fail("not a pointer")
                    mv = get_view(bid, fmt, k, False)
                    try:
                        return mv[off >> sh_bits]
                    except IndexError:
                        fail("out-of-bounds read after the block")
                return _r

            def _mk_vw_int(wfmt: str, sz: int, sh_bits: int, vmask: int):
                amask = sz - 1
                bvw = BV_W[wfmt]

                def _w(a: int, v: int):
                    bid = a >> _SHIFT
                    off = (a & OMASK) - BIAS
                    if bid <= 0 or off < 0:
                        if bid <= 0 or bid >= len(BLK):
                            fail("null pointer dereference" if a == 0 else "not a pointer")
                        if BLK[bid] is None:
                            fail("use-after-free")
                        if BKIND[bid] == 4:
                            fail("write to read-only memory")
                        fail("out-of-bounds write before the block")
                    k = off & amask
                    if k == 0:
                        try:
                            bvw[bid][off >> sh_bits] = v & vmask  # type: ignore[index]
                            return v
                        except ValueError:
                            fail("use-after-free")
                        except IndexError:
                            if bid >= len(BLK):
                                fail("not a pointer")
                            fail("out-of-bounds write after the block")
                        except TypeError:
                            pass
                    if bid >= len(BLK):
                        fail("not a pointer")
                    mv = get_view(bid, wfmt, k, True)
                    try:
                        mv[off >> sh_bits] = v & vmask
                    except IndexError:
                        fail("out-of-bounds write after the block")
                    return v
                return _w

            def _mk_vw_flt(wfmt: str, sz: int, sh_bits: int):
                amask = sz - 1
                bvw = BV_W[wfmt]

                def _w(a: int, v: float):
                    bid = a >> _SHIFT
                    off = (a & OMASK) - BIAS
                    if bid <= 0 or off < 0:
                        if bid <= 0 or bid >= len(BLK):
                            fail("null pointer dereference" if a == 0 else "not a pointer")
                        if BLK[bid] is None:
                            fail("use-after-free")
                        if BKIND[bid] == 4:
                            fail("write to read-only memory")
                        fail("out-of-bounds write before the block")
                    k = off & amask
                    if k == 0:
                        try:
                            bvw[bid][off >> sh_bits] = v  # type: ignore[index]
                            return v
                        except ValueError:
                            fail("use-after-free")
                        except IndexError:
                            if bid >= len(BLK):
                                fail("not a pointer")
                            fail("out-of-bounds write after the block")
                        except TypeError:
                            pass
                    if bid >= len(BLK):
                        fail("not a pointer")
                    mv = get_view(bid, wfmt, k, True)
                    try:
                        mv[off >> sh_bits] = v
                    except IndexError:
                        fail("out-of-bounds write after the block")
                    return v
                return _w

            return (
                _mk_vr("b", 1, 0), _mk_vw_int("B", 1, 0, 0xFF),
                _mk_vr("B", 1, 0), _mk_vw_int("B", 1, 0, 0xFF),
                _mk_vr("h", 2, 1), _mk_vw_int("H", 2, 1, 0xFFFF),
                _mk_vr("H", 2, 1), _mk_vw_int("H", 2, 1, 0xFFFF),
                _mk_vr("i", 4, 2), _mk_vw_int("I", 4, 2, 0xFFFFFFFF),
                _mk_vr("I", 4, 2), _mk_vw_int("I", 4, 2, 0xFFFFFFFF),
                _mk_vr("q", 8, 3), _mk_vw_int("Q", 8, 3, 0xFFFFFFFFFFFFFFFF),
                _mk_vr("Q", 8, 3), _mk_vw_int("Q", 8, 3, 0xFFFFFFFFFFFFFFFF),
                _mk_vr("f", 4, 2), _mk_vw_flt("f", 4, 2),
                _mk_vr("d", 8, 3), _mk_vw_flt("d", 8, 3),
            )

        def _mk_r(sz: int, unpack):
            def _r(a: int):
                bid = a >> _SHIFT
                if bid <= 0 or bid >= len(BLK):
                    fail("null pointer dereference" if a == 0 else "not a pointer")
                blk = BLK[bid]
                if blk is None:
                    fail("use-after-free")
                off = (a & OMASK) - BIAS
                if off < 0:
                    fail("out-of-bounds read before the block")
                if off + sz > BLEN[bid]:
                    fail("out-of-bounds read after the block")
                return unpack(blk, off)[0]
            return _r

        def _mk_w(sz: int, pack):
            def _w(a: int, v):
                bid = a >> _SHIFT
                if bid <= 0 or bid >= len(BLK):
                    fail("null pointer dereference" if a == 0 else "not a pointer")
                blk = BLK[bid]
                if blk is None:
                    fail("use-after-free")
                if BKIND[bid] == 4:
                    fail("write to read-only memory")
                off = (a & OMASK) - BIAS
                if off < 0:
                    fail("out-of-bounds write before the block")
                if off + sz > BLEN[bid]:
                    fail("out-of-bounds write after the block")
                pack(blk, off, v)
                return v
            return _w

        return (
            _mk_r(1, u_b), _mk_w(1, p_b),
            _mk_r(1, _S_b.unpack_from), _mk_w(1, p_b),
            _mk_r(2, u_h), _mk_w(2, p_h),
            _mk_r(2, u_H), _mk_w(2, p_H),
            _mk_r(4, u_i), _mk_w(4, p_i),
            _mk_r(4, u_I), _mk_w(4, p_I),
            _mk_r(8, u_q), _mk_w(8, p_q),
            _mk_r(8, u_Q), _mk_w(8, p_Q),
            _mk_r(4, u_f), _mk_w(4, p_f),
            _mk_r(8, u_d), _mk_w(8, p_d),
        )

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

    def to_u(self, v: int, bits: int) -> int:
        """Integer → unsigned of the given width."""
        return int(v) & self._mask_n(bits)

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
        return int(a) + int(b)

    def sub(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(int(a) - int(b), bits)
        return int(a) - int(b)

    def mul(self, a: int, b: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(int(a) * int(b), bits)
        return int(a) * int(b)

    def neg(self, a: int, signed: int, bits: int) -> int:
        if signed:
            if self.trap and int(a) == -(1 << (bits - 1)):
                self.fail("signed integer overflow")
            return self._trap_s(-int(a), bits)
        return -int(a)

    def bnot(self, a: int, signed: int, bits: int) -> int:
        if signed:
            return self._trap_s(~int(a), bits)
        return ~int(a)

    def band(self, a: int, b: int, signed: int, bits: int) -> int:
        return int(a) & int(b)

    def bor(self, a: int, b: int, signed: int, bits: int) -> int:
        return int(a) | int(b)

    def bxor(self, a: int, b: int, signed: int, bits: int) -> int:
        return int(a) ^ int(b)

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

    def shcount(self, n: int, bits: int) -> int:
        bb = int(n)
        if bb < 0 or bb >= int(bits):
            self.fail("shift exponent out of range")
        return bb

    def shl(self, a: int, b: int, signed: int, bits: int) -> int:
        bb = self.shcount(b, bits)
        if signed:
            if self.trap:
                if int(a) < 0:
                    self.fail("left shift of negative value")
                return self._trap_s(int(a) << bb, bits)
            return int(a) << bb
        return int(a) << bb

    def shr(self, a: int, b: int, signed: int, bits: int) -> int:
        bb = self.shcount(b, bits)
        if signed:
            return int(a) >> bb
        return self.settle(a, bits) >> bb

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

    def _alloc_raw(self, size: int, kind: int, line: int = 0) -> int:
        size = 0 if size < 0 else int(size)
        if self.asan:
            bid = len(self._blk)
            self._blk.append(bytearray(size))
            self._blen.append(size)
            self._bkind.append(kind)
            self._bline.append(line)
            self._bbase.append(None)
            self._bslices.append([])
            self._bcasts.append([])
            self._bviews.append({})
            for lst in self._bv_r.values():
                lst.append(None)
            for lst in self._bv_w.values():
                lst.append(None)
            if kind == 1:
                self._live.add(bid)
            return (bid << _SHIFT) | _BIAS
        if self.HEAP is None:
            self._init_heap()
        aligned = (size + 15) & ~15
        if aligned == 0:
            aligned = 16
        if kind == 1:
            fb = self._free_bins.get(aligned)
            if fb:
                p = fb.pop()
                self.HEAP[p : p + aligned] = bytes(aligned)
                self._alloc_sz[p] = size
                return p
        p = self._hpos
        need = p + aligned
        if need > self._hcap:
            self._grow(need)
        self._hpos = need
        if kind == 1:
            self._alloc_sz[p] = size
        return p

    def _pair(self, p: object) -> tuple[bytearray, int, int, bool]:
        if p == 0 or p is None:
            self.fail("null pointer")
        if not isinstance(p, int):
            self.fail("not a pointer")
        if self.asan:
            bid = p >> _SHIFT
            if bid <= 0 or bid >= len(self._blk):
                self.fail("not a pointer")
            blk = self._blk[bid]
            if blk is None:
                self.fail("use-after-free")
            off = (p & _OMASK) - _BIAS
            return blk, off, self._blen[bid], self._bkind[bid] == 4
        if self.HEAP is None:
            self._init_heap()
        return self.HEAP, p, self._hcap, False  # type: ignore[return-value]

    def _is_mem(self, p: object) -> bool:
        if not isinstance(p, int) or p == 0:
            return False
        if self.asan:
            bid = p >> _SHIFT
            return 0 < bid < len(self._blk)
        return 0 < p < self._hcap

    def bf_rd(self, p: object, byte_off: int, bit_off: int, width: int, signed: int) -> int:
        nbytes = (bit_off + width + 7) // 8
        raw, bo, blen, _ = self._pair(p)
        start = bo + int(byte_off)
        if start < 0 or start + nbytes > blen:
            self.fail("out-of-bounds bitfield read")
        val_raw = int.from_bytes(raw[start : start + nbytes], "little")
        val = (val_raw >> bit_off) & ((1 << width) - 1)
        if signed and (val & (1 << (width - 1))):
            val -= 1 << width
        return val

    def bf_wr(self, p: object, byte_off: int, bit_off: int, width: int, signed: int, v: int) -> int:
        nbytes = (bit_off + width + 7) // 8
        raw, bo, blen, ro = self._pair(p)
        if ro:
            self.fail("write to read-only memory")
        start = bo + int(byte_off)
        if start < 0 or start + nbytes > blen:
            self.fail("out-of-bounds bitfield write")
        mask = ((1 << width) - 1) << bit_off
        iv = int(v)
        bits = iv & ((1 << width) - 1)
        cur = int.from_bytes(raw[start : start + nbytes], "little")
        nxt = (cur & ~mask) | (bits << bit_off)
        raw[start : start + nbytes] = nxt.to_bytes(nbytes, "little")
        if signed and (bits & (1 << (width - 1))):
            return bits - (1 << width)
        return bits

    def slot(self, fmt: str, v: object = 0) -> int:
        es = FMTSZ[fmt]
        p = self._alloc_raw(es, 2, self.line)
        raw, bo, _, _ = self._pair(p)
        code = _STRUCT[fmt]
        if fmt in ("f", "d"):
            struct.pack_into(code, raw, bo, float(v))  # type: ignore[arg-type]
        elif fmt == "P":
            struct.pack_into("<Q", raw, bo, 0 if v is None else int(v))  # type: ignore[arg-type]
        else:
            struct.pack_into(code, raw, bo, int(v))  # type: ignore[arg-type]
        return p

    def arr(self, n: int, fmt: str) -> int:
        n = int(n)
        if n < 0:
            self.fail("negative array length")
        es = FMTSZ[fmt]
        return self._alloc_raw(n * es, 2, self.line)

    def cstr(self, data: bytes) -> int:
        if not data.endswith(b"\x00"):
            data = data + b"\x00"
        p = self._alloc_raw(len(data), 4, self.line)
        raw, bo, _, _ = self._pair(p)
        raw[bo : bo + len(data)] = data
        return p

    def _note_line(self, line: int | None) -> None:
        if line:
            self.line = int(line)

    def malloc(self, n: int, line: int = 0) -> int:
        n = int(n)
        self._note_line(line)
        if n < 0:
            self.fail("malloc of negative size")
        return self._alloc_raw(n, 1, self.line)

    def calloc(self, n: int, sz: int, line: int = 0) -> int:
        self._note_line(line)
        return self.malloc(int(n) * int(sz), line)

    def realloc(self, p: object, n: int, line: int = 0) -> int:
        n = int(n)
        self._note_line(line)
        if p == 0 or p is None:
            return self.malloc(n, line)
        if not isinstance(p, int):
            self.fail("invalid realloc")
        if self.asan:
            bid = p >> _SHIFT
            off = (p & _OMASK) - _BIAS
            if bid <= 0 or bid >= len(self._blk) or off != 0:
                self.fail("invalid realloc")
            blk = self._blk[bid]
            if blk is None or bid not in self._live:
                self.fail("realloc of freed pointer")
            old_n = self._blen[bid]
            nb = self.malloc(n, line)
            m = min(old_n, n)
            if m:
                nraw, nbo, _, _ = self._pair(nb)
                nraw[nbo : nbo + m] = blk[:m]
            self.free(p, line)
            return nb
        old_n = self._alloc_sz.get(p)
        if old_n is None:
            self.fail("invalid realloc")
        nb = self.malloc(n, line)
        m = min(old_n, n)
        if m:
            self.HEAP[nb : nb + m] = self.HEAP[p : p + m]  # type: ignore[index]
        self.free(p, line)
        return nb

    def free(self, p: object, line: int = 0) -> int:
        self._note_line(line)
        if p == 0 or p is None:
            return 0
        if not isinstance(p, int):
            self.fail("free of non-pointer")
        if not self.asan:
            old_n = self._alloc_sz.pop(p, None)
            if old_n is not None:
                aligned = (old_n + 15) & ~15
                if aligned == 0:
                    aligned = 16
                self._free_bins.setdefault(aligned, []).append(p)
            return 0
        bid = p >> _SHIFT
        off = (p & _OMASK) - _BIAS
        if bid <= 0 or bid >= len(self._blk):
            self.fail("free of non-pointer")
        if off != 0:
            self.fail("invalid free of interior pointer")
        if self._bkind[bid] != 1:
            self.fail("free of non-heap pointer")
        if self._blk[bid] is None or bid not in self._live:
            self.fail("double free")
        self._release_blk_views(bid)
        self._blk[bid] = None
        self._live.discard(bid)
        return 0

    def leaks(self) -> str:
        if not self.asan or not self._live:
            return ""
        items = sorted(self._live)
        tot = sum(self._blen[bid] for bid in items)
        parts = [f"line {self._bline[bid]} ({self._blen[bid]} B)" for bid in items[:16]]
        if len(items) > 16:
            parts.append(f"... +{len(items) - 16} more")
        return f"leaked {len(items)} block(s), {tot} byte(s): " + ", ".join(parts)

    def psub(self, a: int, b: int, es: int = 1) -> int:
        if self.asan:
            ba, bb = a >> _SHIFT, b >> _SHIFT
            if ba == 0 or ba != bb:
                self.fail("pointer subtraction of different objects")
            return ((a & _OMASK) - (b & _OMASK)) // es
        return (a - b) // es

    def pcmp(self, op: str, a: int, b: int) -> int:
        if self.asan:
            ba, bb = a >> _SHIFT, b >> _SHIFT
            if ba == 0 or bb == 0 or ba != bb:
                self.fail("pointer comparison of different objects")
            diff = (a & _OMASK) - (b & _OMASK)
        else:
            diff = a - b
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

    def _wr_ptr(self, dst: int, val: int) -> None:
        raw, bo, blen, ro = self._pair(dst)
        if ro:
            self.fail("write to read-only memory")
        if bo < 0 or bo + 8 > blen:
            self.fail("out-of-bounds write " + ("before" if bo < 0 else "after") + " the block")
        _S_Q.pack_into(raw, bo, int(val))

    def _wr_fmt(self, dst: int, fmt: str, val: object) -> None:
        raw, bo, blen, ro = self._pair(dst)
        if ro:
            self.fail("write to read-only memory")
        es = FMTSZ[fmt]
        if bo < 0 or bo + es > blen:
            self.fail("out-of-bounds write " + ("before" if bo < 0 else "after") + " the block")
        struct.pack_into(_STRUCT[fmt], raw, bo, val)

    def qsort(self, base: int, nmemb: int, size: int, compar: object) -> int:
        """C qsort. Elements are raw bytes of `size`; the comparator is a C function."""
        n = int(nmemb)
        sz = int(size)
        if n <= 1 or sz <= 0 or compar is None or compar == 0:
            return 0
        fn = self._ftab[compar] if isinstance(compar, int) else compar
        raw, bo, blen, ro = self._pair(base)
        if ro:
            self.fail("write to read-only memory")
        if bo < 0 or bo + n * sz > blen:
            self.fail("qsort out of bounds")

        def cmp(i: int, j: int) -> int:
            return int(fn(base + i * sz, base + j * sz))  # type: ignore[operator]

        order = sorted(range(n), key=cmp_to_key(cmp))
        chunks = [bytes(raw[bo + i * sz : bo + (i + 1) * sz]) for i in order]
        for i, chunk in enumerate(chunks):
            raw[bo + i * sz : bo + (i + 1) * sz] = chunk
        return 0

    # --- bytes / strings ---------------------------------------------------

    def _copy_bytes_to(self, dst: int, data: bytes) -> int:
        n = len(data)
        if n <= 0:
            return dst
        draw, do, dlen, dro = self._pair(dst)
        if dro:
            self.fail("write to read-only memory")
        if do < 0 or do + n > dlen:
            self.fail("memcpy out of bounds")
        draw[do : do + n] = data
        return dst

    def memcpy(self, dst: int, src: int, n: int) -> int:
        n = int(n)
        if n <= 0:
            return dst
        draw, do, dlen, dro = self._pair(dst)
        sraw, so, slen, _ = self._pair(src)
        if dro:
            self.fail("write to read-only memory")
        if do < 0 or so < 0 or do + n > dlen or so + n > slen:
            self.fail("memcpy out of bounds")
        draw[do : do + n] = sraw[so : so + n]
        return dst

    def memmove(self, dst: int, src: int, n: int) -> int:
        n = int(n)
        if n <= 0:
            return dst
        draw, do, dlen, dro = self._pair(dst)
        sraw, so, slen, _ = self._pair(src)
        if dro:
            self.fail("write to read-only memory")
        if do < 0 or so < 0 or do + n > dlen or so + n > slen:
            self.fail("memmove out of bounds")
        draw[do : do + n] = bytes(sraw[so : so + n])
        return dst

    def memset(self, dst: int, c: int, n: int) -> int:
        n = int(n)
        if n <= 0:
            return dst
        draw, do, dlen, dro = self._pair(dst)
        if dro:
            self.fail("write to read-only memory")
        if do < 0 or do + n > dlen:
            self.fail("memset out of bounds")
        draw[do : do + n] = bytes([int(c) & 255]) * n
        return dst

    def memcmp(self, a: int, b: int, n: int) -> int:
        n = int(n)
        if n <= 0:
            return 0
        araw, ao, alen, _ = self._pair(a)
        braw, bo, blen, _ = self._pair(b)
        if ao < 0 or bo < 0 or ao + n > alen or bo + n > blen:
            self.fail("memcmp out of bounds")
        for i in range(n):
            d = araw[ao + i] - braw[bo + i]
            if d:
                return d
        return 0

    def _walk(self, p: object) -> bytes:
        raw, bo, blen, _ = self._pair(p)
        if bo < 0 or bo >= blen:
            self.fail("string pointer out of bounds")
        end = raw.find(b"\x00", bo, blen)
        if end < 0:
            self.fail("missing NUL terminator")
        return bytes(raw[bo:end])

    def strlen(self, p: int) -> int:
        return len(self._walk(p))

    def strcmp(self, a: int, b: int) -> int:
        aa, bb = self._walk(a), self._walk(b)
        if aa < bb:
            return -1
        if aa > bb:
            return 1
        return 0

    def strncmp(self, a: int, b: int, n: int) -> int:
        n = int(n)
        araw, ao, alen, _ = self._pair(a)
        braw, bo, blen, _ = self._pair(b)
        for i in range(n):
            if ao + i >= alen or bo + i >= blen:
                self.fail("strncmp out of bounds")
            ca, cb = araw[ao + i], braw[bo + i]
            if ca != cb or ca == 0:
                return int(ca) - int(cb)
        return 0

    def strcpy(self, dst: int, src: int) -> int:
        data = self._walk(src) + b"\x00"
        return self._copy_bytes_to(dst, data)

    def strncpy(self, dst: int, src: int, n: int) -> int:
        n = int(n)
        raw = self._walk(src)
        if len(raw) >= n:
            blob = raw[:n]
        else:
            blob = raw + b"\x00" * (n - len(raw))
        return self._copy_bytes_to(dst, blob)

    def strcat(self, dst: int, src: int) -> int:
        n = self.strlen(dst)
        self.strcpy(dst + n, src)
        return dst

    def strchr(self, s: int, c: int) -> int:
        c = int(c) & 255
        raw, bo, blen, _ = self._pair(s)
        i = bo
        while i < blen:
            b = raw[i]
            if b == c:
                return s + (i - bo)
            if b == 0:
                return 0
            i += 1
        self.fail("strchr walked off the block")
        return 0

    def strstr(self, h: int, n: int) -> int:
        hay, ndl = self._walk(h), self._walk(n)
        if ndl == b"":
            return h
        i = hay.find(ndl)
        if i < 0:
            return 0
        return h + i

    def atoi(self, p: int) -> int:
        raw, i, blen, _ = self._pair(p)
        while i < blen and raw[i] in (32, 9, 10, 13, 11, 12):
            i += 1
        if i >= blen:
            return 0
        sign = 1
        if raw[i] == 45:
            sign = -1
            i += 1
        elif raw[i] == 43:
            i += 1
        v = 0
        while i < blen and 48 <= raw[i] <= 57:
            v = v * 10 + (raw[i] - 48)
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

    def f32(self, v: object) -> float:
        return _f32_round(v)  # type: ignore[arg-type]

    def select_fdiv32(self):
        return _fdiv32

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

    def m_modf(self, x: object, ip: int) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf:
            self._wr_fmt(ip, "d", xf)
            return xf
        if math.isinf(xf):
            self._wr_fmt(ip, "d", xf)
            return math.copysign(0.0, xf)
        frac, integ = math.modf(xf)
        self._wr_fmt(ip, "d", integ)
        return frac

    def m_frexp(self, x: object, exp: int) -> float:
        xf = float(x)  # type: ignore[arg-type]
        if xf != xf or math.isinf(xf) or xf == 0.0:
            self._wr_fmt(exp, "i", 0)
            return xf
        mant, e = math.frexp(xf)
        self._wr_fmt(exp, "i", int(e))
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

    def _fobj(self, f: object) -> FileObj | None:
        if isinstance(f, int):
            return self._files.get(f)
        if isinstance(f, FileObj):
            return f
        return None

    def _write(self, dest: object, data: bytes) -> int:
        fo = self._fobj(dest)
        if fo is None:
            self.fail("bad FILE*")
            return 0
        if fo.kind == "out":
            self.out += data
            return len(data)
        if fo.kind == "err":
            self.err += data
            return len(data)
        if fo.kind == "file" and fo.fh is not None:
            fo.fh.write(data)
            return len(data)
        self.fail("bad FILE*")
        return 0

    def printf(self, fmt: object, *args: object) -> int:
        return self._write(self.stdout, self.format(fmt, args))

    def fprintf(self, stream: object, fmt: object, *args: object) -> int:
        return self._write(stream, self.format(fmt, args))

    def sprintf(self, dst: int, fmt: object, *args: object) -> int:
        data = self.format(fmt, args) + b"\x00"
        self._copy_bytes_to(dst, data)
        return len(data) - 1

    def snprintf(self, dst: int, n: int, fmt: object, *args: object) -> int:
        data = self.format(fmt, args)
        n = int(n)
        if n <= 0:
            return len(data)
        take = data[: n - 1] + b"\x00"
        self._copy_bytes_to(dst, take)
        return len(data)

    def puts(self, s: int) -> int:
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
        """Map a bare flat-heap failure back to a C runtime error."""
        if isinstance(exc, IndexError):
            return "out-of-bounds access after the block"
        if isinstance(exc, struct.error):
            return "out-of-bounds access"
        return None

    def _set_errno(self, code: int) -> None:
        if not self._errno_ptr:
            self._errno_ptr = self._alloc_raw(4, 5, 0)
        self._wr_fmt(self._errno_ptr, "i", int(code))

    def _get_errno(self) -> int:
        if not self._errno_ptr:
            return 0
        raw, bo, _, _ = self._pair(self._errno_ptr)
        return _S_i.unpack_from(raw, bo)[0]

    def errno_loc(self) -> int:
        if not self._errno_ptr:
            self._errno_ptr = self._alloc_raw(4, 5, 0)
        return self._errno_ptr

    def fopen(self, path: int, mode: int) -> int:
        p = self._walk(path).decode("latin1")
        m = self._walk(mode).decode("latin1")
        if "b" not in m:
            m += "b"
        try:
            fh = open(p, m)
        except OSError as exc:
            self._set_errno(exc.errno or 2)
            return 0
        fid = self._next_fid
        self._next_fid += 1
        self._files[fid] = FileObj("file", fh)
        return fid

    def fclose(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is not None and fo.fh is not None:
            fo.fh.close()
            fo.fh = None
            return 0
        return -1

    def fflush(self, f: object) -> int:
        if f == 0 or f is None:
            for fo in self._files.values():
                if fo.fh is not None:
                    try:
                        fo.fh.flush()
                    except OSError:
                        pass
            return 0
        fo = self._fobj(f)
        if fo is not None:
            if fo.fh is not None:
                try:
                    fo.fh.flush()
                except OSError as exc:
                    fo.err = True
                    self._set_errno(exc.errno or 5)
                    return -1
            return 0
        return -1

    def fgetc(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is None:
            self.fail("fgetc of bad FILE")
            return -1
        if fo.pushback:
            return fo.pushback.pop()
        if fo.kind in ("in", "out"):
            c = self.getchar()
            if c < 0:
                fo.eof = True
            return c
        if fo.fh is None:
            self.fail("fgetc of bad FILE")
            return -1
        b = fo.fh.read(1)
        if not b:
            fo.eof = True
            return -1
        return b[0]

    def ungetc(self, c: int, f: object) -> int:
        fo = self._fobj(f)
        if fo is None:
            self.fail("ungetc of bad FILE")
            return -1
        c = int(c)
        if c == -1:
            return -1
        fo.eof = False
        b = c & 255
        fo.pushback.append(b)
        return b

    def fgets(self, s: int, size: int, f: object) -> int:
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
        self._copy_bytes_to(s, bytes(out))
        return s

    def fputs(self, s: int, f: object) -> int:
        self._write(f, self._walk(s))
        return 0

    def fseek(self, f: object, offset: int, whence: int) -> int:
        fo = self._fobj(f)
        if fo is None or fo.fh is None:
            self._set_errno(9)
            return -1
        fo.pushback.clear()
        fo.eof = False
        try:
            fo.fh.seek(int(offset), int(whence))
            return 0
        except OSError as exc:
            fo.err = True
            self._set_errno(exc.errno or 22)
            return -1

    def ftell(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is None or fo.fh is None:
            self._set_errno(9)
            return -1
        try:
            return int(fo.fh.tell()) - len(fo.pushback)
        except OSError as exc:
            fo.err = True
            self._set_errno(exc.errno or 22)
            return -1

    def rewind(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is not None:
            fo.pushback.clear()
            fo.eof = False
            fo.err = False
            if fo.fh is not None:
                fo.fh.seek(0, 0)
        return 0

    def feof(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is None:
            return 0
        return 1 if fo.eof else 0

    def ferror(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is None:
            return 0
        return 1 if fo.err else 0

    def clearerr(self, f: object) -> int:
        fo = self._fobj(f)
        if fo is not None:
            fo.eof = False
            fo.err = False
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

    def _va_obj(self, ap: object) -> list | None:
        if isinstance(ap, int):
            return self._vas.get(ap)
        if isinstance(ap, list):
            return ap
        return None

    def vprintf(self, fmt: object, ap: object) -> int:
        va = self._va_obj(ap)
        args = va[0][va[1]:] if va is not None else ()
        return self.printf(fmt, *args)

    def vfprintf(self, stream: object, fmt: object, ap: object) -> int:
        va = self._va_obj(ap)
        args = va[0][va[1]:] if va is not None else ()
        return self.fprintf(stream, fmt, *args)

    def vsprintf(self, dst: int, fmt: object, ap: object) -> int:
        va = self._va_obj(ap)
        args = va[0][va[1]:] if va is not None else ()
        return self.sprintf(dst, fmt, *args)

    def vsnprintf(self, dst: int, n: int, fmt: object, ap: object) -> int:
        va = self._va_obj(ap)
        args = va[0][va[1]:] if va is not None else ()
        return self.snprintf(dst, n, fmt, *args)

    def va_start(self, raw_args: tuple) -> int:
        vid = self._next_va
        self._next_va += 1
        self._vas[vid] = [raw_args, 0]
        return vid

    def va_copy(self, src: object) -> int:
        va = self._va_obj(src)
        if va is None or len(va) < 2:
            self.fail("invalid va_list in va_copy")
            return 0
        vid = self._next_va
        self._next_va += 1
        self._vas[vid] = [va[0], va[1]]
        return vid

    def va_arg(self, ap: object) -> object:
        va = self._va_obj(ap)
        if va is None or len(va) < 2:
            self.fail("invalid va_list in va_arg")
            return 0
        args, idx = va[0], va[1]
        if idx >= len(args):
            self.fail("va_arg past end of variadic arguments")
        va[1] = idx + 1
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
            self._wr_fmt(dst, fc, val)  # type: ignore[arg-type]

        def _store_float(dst: object, val: float, length: str) -> None:
            fc = "d" if length in ("l", "L") else "f"
            self._wr_fmt(dst, fc, float(val))  # type: ignore[arg-type]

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
                    self._copy_bytes_to(args[ai], chunk)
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
                    self._copy_bytes_to(args[ai], chunk)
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
                    self._copy_bytes_to(args[ai], chunk)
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

    def fread(self, ptr: int, size: int, nmemb: int, f: object) -> int:
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        fo = self._fobj(f)
        if fo is None:
            self.fail("fread of bad FILE")
            return 0
        out = bytearray()
        while fo.pushback and len(out) < need:
            out.append(fo.pushback.pop())
        rem = need - len(out)
        if rem > 0:
            if fo.kind in ("in", "out"):
                for _ in range(rem):
                    c = self.getchar()
                    if c < 0:
                        fo.eof = True
                        break
                    out.append(c)
            elif fo.fh is not None:
                data = fo.fh.read(rem)
                if len(data) < rem:
                    fo.eof = True
                out.extend(data)
            else:
                self.fail("fread of bad FILE")
        if not out:
            return 0
        self._copy_bytes_to(ptr, bytes(out))
        return len(out) // size if size else 0

    def fwrite(self, ptr: int, size: int, nmemb: int, f: object) -> int:
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        raw, bo, blen, _ = self._pair(ptr)
        if bo < 0 or bo + need > blen:
            self.fail("fwrite out of bounds")
        self._write(f, bytes(raw[bo : bo + need]))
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

    def memchr(self, s: int, c: int, n: int) -> int:
        n = int(n)
        if n <= 0:
            return 0
        raw, bo, blen, _ = self._pair(s)
        if bo < 0 or bo + n > blen:
            self.fail("memchr out of bounds")
        target = int(c) & 255
        pos = raw.find(bytes([target]), bo, bo + n)
        if pos < 0:
            return 0
        return s + (pos - bo)

    def strrchr(self, s: int, c: int) -> int:
        data = self._walk(s)
        target = int(c) & 255
        if target == 0:
            return s + len(data)
        pos = data.rfind(bytes([target]))
        if pos < 0:
            return 0
        return s + pos

    def strcspn(self, s: int, reject: int) -> int:
        ds = self._walk(s)
        dr = set(self._walk(reject))
        for i, b in enumerate(ds):
            if b in dr:
                return i
        return len(ds)

    def strspn(self, s: int, accept: int) -> int:
        ds = self._walk(s)
        da = set(self._walk(accept))
        for i, b in enumerate(ds):
            if b not in da:
                return i
        return len(ds)

    def strpbrk(self, s: int, accept: int) -> int:
        ds = self._walk(s)
        da = set(self._walk(accept))
        for i, b in enumerate(ds):
            if b in da:
                return s + i
        return 0

    def strncat(self, dst: int, src: int, n: int) -> int:
        n = int(n)
        d = self._walk(dst)
        s = self._walk(src)[:n]
        tail = s + b"\x00"
        self._copy_bytes_to(dst + len(d), tail)
        return dst

    def strdup(self, s: int, line: int = 0) -> int:
        data = self._walk(s) + b"\x00"
        p = self.malloc(len(data), line)
        self._copy_bytes_to(p, data)
        return p

    def strerror(self, errnum: int) -> int:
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

    def _strto_int(self, nptr: int, endptr: int, base: int, bits: int, signed: bool) -> int:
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
                self._wr_ptr(endptr, nptr)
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
            if base == 16 and dstart >= 2 and raw[dstart - 1] in "xX" and raw[dstart - 2] == "0":
                if endptr != 0 and endptr is not None:
                    self._wr_ptr(endptr, nptr + dstart - 1)
                return 0
            if endptr != 0 and endptr is not None:
                self._wr_ptr(endptr, nptr)
            return 0
        if endptr != 0 and endptr is not None:
            self._wr_ptr(endptr, nptr + i)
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

    def strtol(self, nptr: int, endptr: int, base: int) -> int:
        return self._strto_int(nptr, endptr, base, self.mlong, True)

    def strtoul(self, nptr: int, endptr: int, base: int) -> int:
        return self._strto_int(nptr, endptr, base, self.mlong, False)

    def strtoll(self, nptr: int, endptr: int, base: int) -> int:
        return self._strto_int(nptr, endptr, base, 64, True)

    def strtoull(self, nptr: int, endptr: int, base: int) -> int:
        return self._strto_int(nptr, endptr, base, 64, False)

    def strtod(self, nptr: int, endptr: int) -> float:
        raw = self._walk(nptr).decode("latin1")
        i = 0
        n = len(raw)
        while i < n and raw[i] in " \t\n\r\v\f":
            i += 1
        m = re.match(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan)", raw[i:], re.I)
        if not m:
            if endptr != 0 and endptr is not None:
                self._wr_ptr(endptr, nptr)
            return 0.0
        end = i + m.end()
        if endptr != 0 and endptr is not None:
            self._wr_ptr(endptr, nptr + end)
        val = float(m.group(0))
        if math.isinf(val) and not m.group(0).lower().lstrip("+-").startswith("inf"):
            self._set_errno(34)
        return val

    def atol(self, p: int) -> int:
        return self.strtol(p, 0, 10)

    def atoll(self, p: int) -> int:
        return self.strtoll(p, 0, 10)

    def atof(self, p: int) -> float:
        return self.strtod(p, 0)

    def cllabs(self, v: int) -> int:
        v = int(v)
        return -v if v < 0 else v

    def bsearch(self, key: int, base: int, nmemb: int, size: int, compar: object) -> int:
        nmemb, size = int(nmemb), int(size)
        fn = self._ftab[compar] if isinstance(compar, int) else compar
        lo, hi = 0, nmemb - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            elem = base + mid * size
            cmp = int(fn(key, elem))  # type: ignore[operator]
            if cmp == 0:
                return elem
            if cmp < 0:
                hi = mid - 1
            else:
                lo = mid + 1
        return 0

    def getenv(self, name: int) -> int:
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

    def make_argv(self) -> int:
        strs = [self.cstr(a.encode("latin1", "replace")) for a in self._argv_strs]
        p = self._alloc_raw(8 * (len(strs) + 1), 5, 0)
        for i, s in enumerate(strs):
            self._wr_ptr(p + i * 8, s)
        self._wr_ptr(p + len(strs) * 8, 0)
        self._argv_ptr = p
        return p

    def close_files(self) -> None:
        for fo in self._files.values():
            if fo.fh is not None:
                try:
                    fo.fh.close()
                except Exception:
                    pass
                fo.fh = None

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
        except (IndexError, AttributeError, TypeError, struct.error) as e:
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
_F32_INF = math.inf
_F32_NINF = -math.inf
_F32_NAN = math.nan
_F32_COPYSIGN = math.copysign
_F32_SERR = struct.error


def _f32_round(
    v: float,
    _pk=_F32_PACK,
    _up=_F32_UNPACK,
    _O=OverflowError,
    _E=_F32_SERR,
    _I=_F32_INF,
    _N=_F32_NINF,
) -> float:
    try:
        return _up(_pk(v))[0]
    except (_O, _E):
        return _I if v > 0 else _N


def _fdiv32(
    a: float,
    b: float,
    _pk=_F32_PACK,
    _up=_F32_UNPACK,
    _Z=ZeroDivisionError,
    _O=OverflowError,
    _E=_F32_SERR,
    _I=_F32_INF,
    _N=_F32_NAN,
    _cs=_F32_COPYSIGN,
) -> float:
    try:
        return _up(_pk(a / b))[0]
    except _Z:
        if a == 0.0 or a != a:
            return _N
        return _cs(_I, _cs(1.0, a) * _cs(1.0, b))
    except (_O, _E):
        return _cs(_I, _cs(1.0, a) * _cs(1.0, b))


def select_f32(backend: str = "auto"):
    """Return IEEE-754 binary32 rounder using stdlib struct (no NumPy dependency)."""
    return _f32_round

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

#!/usr/bin/env python3
"""Comprehensive LibPy test suite: libm vs gcc/glibc, TLSF stress, dynamic process singleton, tree-shaking."""

import math
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import libpy
from libpy import alloc, bundle, libm, process


def f64_bits(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def test_libm_vs_gcc():
    c_code = r"""
#include <stdio.h>
#include <math.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>

static void show(const char *tag, double v, int err) {
    uint64_t b;
    memcpy(&b, &v, 8);
    if (isnan(v)) {
        printf("%s NAN %d\n", tag, err);
    } else {
        printf("%s %016llx %d\n", tag, (unsigned long long)b, err);
    }
}

#define T1(name, fn, x) do { errno = 0; double r = fn(x); show(name, r, errno); } while (0)
#define T2(name, fn, x, y) do { errno = 0; double r = fn(x, y); show(name, r, errno); } while (0)

int main(void) {
    volatile double pz = 0.0, nz = -0.0, pinf = INFINITY, ninf = -INFINITY, qnan = NAN;
    T1("sqrt_pz", sqrt, pz);
    T1("sqrt_nz", sqrt, nz);
    T1("sqrt_neg", sqrt, -1.0);
    T1("sqrt_inf", sqrt, pinf);
    T1("sqrt_nan", sqrt, qnan);

    T1("log_pz", log, pz);
    T1("log_nz", log, nz);
    T1("log_neg", log, -1.0);
    T1("log_inf", log, pinf);
    T1("log10_pz", log10, pz);
    T1("log2_neg", log2, -2.0);

    T1("sin_inf", sin, pinf);
    T1("cos_ninf", cos, ninf);
    T1("tan_inf", tan, pinf);
    T1("asin_oob", asin, 2.0);
    T1("acos_oob", acos, -2.0);

    T1("sinh_ovf", sinh, 1000.0);
    T1("sinh_novf", sinh, -1000.0);
    T1("cosh_ovf", cosh, -1000.0);
    T1("exp_ovf", exp, 1000.0);
    T1("exp2_ovf", exp2, 2000.0);

    T2("pow_nz_m3", pow, nz, -3.0);
    T2("pow_nz_m2", pow, nz, -2.0);
    T2("pow_pz_m3", pow, pz, -3.0);
    T2("pow_m1_inf", pow, -1.0, pinf);
    T2("pow_1_nan", pow, 1.0, qnan);
    T2("pow_nan_0", pow, qnan, pz);
    T2("pow_neg_half", pow, -2.0, 0.5);
    T2("pow_ovf_odd", pow, -2.0, 1025.0);
    T2("pow_ovf_even", pow, -2.0, 1024.0);

    T1("floor_nz", floor, nz);
    T1("ceil_nz", ceil, nz);
    T1("ceil_m05", ceil, -0.5);
    T1("trunc_m05", trunc, -0.5);
    T1("round_p05", round, 0.5);
    T1("round_m05", round, -0.5);
    T1("round_m04", round, -0.4);
    T1("cbrt_m8", cbrt, -8.0);
    T1("cbrt_nz", cbrt, nz);

    T2("fmod_z", fmod, 1.0, pz);
    T2("fmod_inf", fmod, pinf, 1.0);
    T2("fmod_nz", fmod, nz, 1.0);
    T2("fmin_znz", fmin, pz, nz);
    T2("fmax_znz", fmax, nz, pz);
    T2("fmin_nan", fmin, qnan, 2.5);
    T2("fmax_nan", fmax, 2.5, qnan);
    T2("hypot_inf_nan", hypot, pinf, qnan);

    errno = 0; double ld = ldexp(-1.0, 2000); show("ldexp_ovf", ld, errno);
    double ip = 0; double mf = modf(ninf, &ip);
    show("modf_ninf_f", mf, 0); show("modf_ninf_i", ip, 0);
    int fe = 99; double fr = frexp(nz, &fe);
    show("frexp_nz_m", fr, fe);
    return 0;
}
"""
    with tempfile.TemporaryDirectory() as td:
        cpath = Path(td) / "t.c"
        exe = Path(td) / "t"
        cpath.write_text(c_code)
        subprocess.run(["gcc", "-O0", "-fno-builtin", str(cpath), "-lm", "-o", str(exe)], check=True)
        gcc_lines = subprocess.check_output([str(exe)], text=True).strip().splitlines()

    err_box = [0]
    def on_err(e):
        err_box[0] = e

    def run1(fn, x):
        err_box[0] = 0
        r = fn(x, on_err)
        return r, err_box[0]

    def run2(fn, x, y):
        err_box[0] = 0
        r = fn(x, y, on_err)
        return r, err_box[0]

    pz, nz, pinf, ninf, qnan = 0.0, -0.0, math.inf, -math.inf, math.nan
    cases = [
        ("sqrt_pz", *run1(libm.sqrt, pz)),
        ("sqrt_nz", *run1(libm.sqrt, nz)),
        ("sqrt_neg", *run1(libm.sqrt, -1.0)),
        ("sqrt_inf", *run1(libm.sqrt, pinf)),
        ("sqrt_nan", *run1(libm.sqrt, qnan)),

        ("log_pz", *run1(libm.log, pz)),
        ("log_nz", *run1(libm.log, nz)),
        ("log_neg", *run1(libm.log, -1.0)),
        ("log_inf", *run1(libm.log, pinf)),
        ("log10_pz", *run1(libm.log10, pz)),
        ("log2_neg", *run1(libm.log2, -2.0)),

        ("sin_inf", *run1(libm.sin, pinf)),
        ("cos_ninf", *run1(libm.cos, ninf)),
        ("tan_inf", *run1(libm.tan, pinf)),
        ("asin_oob", *run1(libm.asin, 2.0)),
        ("acos_oob", *run1(libm.acos, -2.0)),

        ("sinh_ovf", *run1(libm.sinh, 1000.0)),
        ("sinh_novf", *run1(libm.sinh, -1000.0)),
        ("cosh_ovf", *run1(libm.cosh, -1000.0)),
        ("exp_ovf", *run1(libm.exp, 1000.0)),
        ("exp2_ovf", *run1(libm.exp2, 2000.0)),

        ("pow_nz_m3", *run2(libm.pow, nz, -3.0)),
        ("pow_nz_m2", *run2(libm.pow, nz, -2.0)),
        ("pow_pz_m3", *run2(libm.pow, pz, -3.0)),
        ("pow_m1_inf", *run2(libm.pow, -1.0, pinf)),
        ("pow_1_nan", *run2(libm.pow, 1.0, qnan)),
        ("pow_nan_0", *run2(libm.pow, qnan, pz)),
        ("pow_neg_half", *run2(libm.pow, -2.0, 0.5)),
        ("pow_ovf_odd", *run2(libm.pow, -2.0, 1025.0)),
        ("pow_ovf_even", *run2(libm.pow, -2.0, 1024.0)),

        ("floor_nz", *run1(libm.floor, nz)),
        ("ceil_nz", *run1(libm.ceil, nz)),
        ("ceil_m05", *run1(libm.ceil, -0.5)),
        ("trunc_m05", *run1(libm.trunc, -0.5)),
        ("round_p05", *run1(libm.round, 0.5)),
        ("round_m05", *run1(libm.round, -0.5)),
        ("round_m04", *run1(libm.round, -0.4)),
        ("cbrt_m8", *run1(libm.cbrt, -8.0)),
        ("cbrt_nz", *run1(libm.cbrt, nz)),

        ("fmod_z", *run2(libm.fmod, 1.0, pz)),
        ("fmod_inf", *run2(libm.fmod, pinf, 1.0)),
        ("fmod_nz", *run2(libm.fmod, nz, 1.0)),
        ("fmin_znz", *run2(libm.fmin, pz, nz)),
        ("fmax_znz", *run2(libm.fmax, nz, pz)),
        ("fmin_nan", *run2(libm.fmin, qnan, 2.5)),
        ("fmax_nan", *run2(libm.fmax, 2.5, qnan)),
        ("hypot_inf_nan", *run2(libm.hypot, pinf, qnan)),

        ("ldexp_ovf", *run2(libm.ldexp, -1.0, 2000)),
    ]
    mf, ip = libm.modf_pair(ninf)
    cases.append(("modf_ninf_f", mf, 0))
    cases.append(("modf_ninf_i", ip, 0))
    fr, fe = libm.frexp_pair(nz)
    cases.append(("frexp_nz_m", fr, fe))

    assert len(cases) == len(gcc_lines), (len(cases), len(gcc_lines))
    for (tag, val, err), gline in zip(cases, gcc_lines):
        py_line = f"{tag} NAN {err}" if math.isnan(val) else f"{tag} {f64_bits(val):016x} {err}"
        py_v, py_e = py_line.rsplit(" ", 1); g_v, g_e = gline.rsplit(" ", 1)
        assert py_v == g_v, f"BIT MISMATCH {tag}: py={py_v!r} vs gcc={g_v!r}"
        if g_e != "0": assert py_e == g_e, f"ERRNO MISMATCH {tag}: py={py_e} vs gcc={g_e}"
    print(f"PASS test_libm_vs_gcc ({len(cases)} cases exact bit+errno parity)")


def test_tlsf_stress():
    mem = process.FlatMemory(4096)
    heap = alloc.TLSFHeap(mem.get_buf, mem.reserve, brk=64)
    rng = random.Random(42)
    live: dict[int, tuple[int, int]] = {}  # ptr -> (size, byte_fill)

    for step in range(4000):
        op = rng.random()
        if op < 0.50 or not live:
            sz = rng.choice([0, 1, 7, 16, 24, 33, 64, 128, 300, 1024, 4096])
            fill = rng.randrange(1, 255)
            p = heap.malloc(sz) if step % 3 else heap.calloc(1, sz)
            assert p != 0 and (p & 15) == 0
            if step % 3 == 0 and sz > 0:
                assert mem.buf[p : p + sz] == bytes(sz)
            if sz > 0:
                mem.buf[p : p + sz] = bytes([fill]) * sz
            live[p] = (sz, fill)
        elif op < 0.75:
            p = rng.choice(list(live.keys()))
            sz, fill = live[p]
            if sz > 0:
                assert mem.buf[p : p + sz] == bytes([fill]) * sz
            nsz = rng.choice([1, 15, 64, 500, 2048])
            q = heap.realloc(p, nsz)
            assert q != 0 and (q & 15) == 0
            keep = min(sz, nsz)
            if keep > 0:
                assert mem.buf[q : q + keep] == bytes([fill]) * keep
            nfill = rng.randrange(1, 255)
            mem.buf[q : q + nsz] = bytes([nfill]) * nsz
            del live[p]
            live[q] = (nsz, nfill)
        else:
            p = rng.choice(list(live.keys()))
            sz, fill = live.pop(p)
            if sz > 0:
                assert mem.buf[p : p + sz] == bytes([fill]) * sz
            heap.free(p)

    for p, (sz, fill) in list(live.items()):
        if sz > 0:
            assert mem.buf[p : p + sz] == bytes([fill]) * sz
        heap.free(p)
    assert heap.brk == 64, f"Expected full coalescing back to brk=64, got {heap.brk}"
    assert heap._bm == 0 and not heap._fs and not heap._fe
    print("PASS test_tlsf_stress (4000 ops, exact coalescing back to brk=64)")


def test_dynamic_singleton():
    process.reset_runtime()
    rt1 = libpy.get_runtime()
    rt2 = libpy.get_runtime()
    assert rt1 is rt2
    p = rt1.heap.malloc(32)
    rt1.mem.write_bytes(p, b"hello libpy\x00")
    assert rt2.mem.read_cstr(p) == b"hello libpy"
    rt2.heap.free(p)
    process.reset_runtime()
    print("PASS test_dynamic_singleton (shared heap/mem across modules)")


def test_tree_shaking():
    m_small = bundle.extract_libm_subset({"sin", "sqrt"})
    assert "def sin(" in m_small and "def sqrt(" in m_small
    assert "def pow(" not in m_small and "def cbrt(" not in m_small
    lc_small = bundle.extract_libc_subset({"sscanf"})
    assert "def sscanf(" in lc_small
    assert "def strftime(" not in lc_small and "def localtime(" not in lc_small
    fmt_only = bundle.extract_stdio_fmt()
    assert "def format_c(" in fmt_only and "class Stdio" not in fmt_only
    print(
        f"PASS test_tree_shaking (libm_2={len(m_small)}B, libc_sscanf={len(lc_small)}B, stdio_fmt={len(fmt_only)}B)"
    )


if __name__ == "__main__":
    test_libm_vs_gcc()
    test_tlsf_stress()
    test_dynamic_singleton()
    test_tree_shaking()
    print("ALL LIBPY TESTS OK")

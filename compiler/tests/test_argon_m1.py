"""Tests for Argon Milestone 1 upgrades:
1. Dynamic float32 backend (NumPy 2 / NumPy 1 / pure-Python struct F32 fallback).
2. x86-64 System V ABI bitfields (struct/union, :0, signed/unsigned/_Bool, ops, init, errors).
3. Essential libc + errno.h + stdarg.h (user variadic functions, vsnprintf, sscanf, strto*, etc.).
4. Multi-file compilation (per-TU static/macro isolation, shared extern) and --standalone output.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CPYAST = ROOT / "cpyast.py"


def _run_both(code: str, *, stdin: str = "", env_extra: dict[str, str] | None = None) -> tuple[str, str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    with tempfile.TemporaryDirectory() as td:
        cfile = os.path.join(td, "t.c")
        gbin = os.path.join(td, "t")
        with open(cfile, "w", encoding="utf-8") as f:
            f.write(code)
        subprocess.check_call(["gcc", "-O0", cfile, "-o", gbin])
        g_out = subprocess.check_output([gbin], input=stdin, text=True, env=env)
        c_out = subprocess.check_output(
            [sys.executable, str(CPYAST), "--run", cfile],
            input=stdin,
            text=True,
            env=env,
        )
        return g_out, c_out


def test_float_backends() -> None:
    code = r"""
#include <stdio.h>
int main(void) {
    float zf = 0.0f, nzf = -0.0f, pf = 1.0f, nf = -1.0f;
    double zd = 0.0, nzd = -0.0, pd = 1.0, nd = -1.0;
    float a = 1.0f / 3.0f;
    float b = 16777216.0f + 1.0f;
    float big = 16777216.0f;
    float *bp = &big;
    float rpre = ++(*bp);
    float m01 = 0.1f * 3.0f;
    float ov1 = 3e38f * 10.0f, ov2 = -3e38f * 10.0f;
    float f1 = pf / zf, f2 = zf / zf, f3 = nf / zf, f4 = pf / nzf;
    double d1 = pd / zd, d2 = zd / zd, d3 = nd / zd, d4 = pd / nzd;
    float cd = 1.0f; cd /= zf;
    double cdd = -1.0; cdd /= zd;
    printf("%.9g %.1f %.1f %.1f %.9f\n", (double)a, (double)b, (double)big, (double)rpre, (double)m01);
    printf("ov: %.1f %.1f\n", (double)ov1, (double)ov2);
    printf("fdiv: %.1f %d %.1f %.1f\n", (double)f1, f2 != f2, (double)f3, (double)f4);
    printf("ddiv: %.1f %d %.1f %.1f\n", d1, d2 != d2, d3, d4);
    printf("cdiv: %.1f %.1f\n", (double)cd, cdd);
    return 0;
}
"""
    for backend in ("auto", "struct"):
        g_out, c_out = _run_both(code, env_extra={"CPYAST_FLOAT_BACKEND": backend})
        assert g_out == c_out, f"float backend={backend} mismatch:\nGCC: {g_out}\nCPY: {c_out}"


def test_bitfields() -> None:
    code = r"""
#include <stdio.h>
#include <stddef.h>
#include <stdbool.h>

struct S1 { char a; int : 0; char b; };
struct S2 { char a; int : 5; char b; };
struct S3 { unsigned a : 3; unsigned b : 5; int c : 4; };
struct S4 { unsigned a : 30; unsigned b : 5; };
struct S5 { _Bool flag : 1; int s : 3; unsigned u : 4; unsigned long long big : 40; };
union U1 { int a : 3; unsigned b : 5; char c; };

static struct S3 g1 = { 5, 29, -3 };
struct S3 g2 = { .c = -5, .a = 7 };

int main(void) {
    printf("sizes: %zu %zu %zu %zu %zu %zu\n",
           sizeof(struct S1), sizeof(struct S2), sizeof(struct S3),
           sizeof(struct S4), sizeof(struct S5), sizeof(union U1));
    printf("glob: %u %u %d | %u %u %d\n", g1.a, g1.b, g1.c, g2.a, g2.b, g2.c);

    struct S3 s = { 5, 29, -3 };
    s.a += 5;
    int r1 = (s.c = 7);
    int r2 = (s.c = 8);
    int r3 = ++s.c;
    int r4 = s.c--;
    printf("ops: %u %u %d r=%d,%d,%d,%d\n", s.a, s.b, s.c, r1, r2, r3, r4);

    struct S5 s5 = { 1, -4, 15, 0x123456789ULL };
    s5.flag = 42;
    printf("s5: %d %d %u %llu\n", (int)s5.flag, s5.s, s5.u, s5.big);

    union U1 u;
    u.c = 0;
    u.b = 29;
    printf("union: %d %u %d\n", u.a, u.b, (int)(unsigned char)u.c);

    struct S3 *p = &s;
    p->b = 31;
    p->b += 2;
    printf("ptr: %u\n", p->b);
    return 0;
}
"""
    g_out, c_out = _run_both(code)
    assert g_out == c_out, f"bitfields mismatch:\nGCC:\n{g_out}\nCPY:\n{c_out}"

    with tempfile.TemporaryDirectory() as td:
        for name, bad in [
            ("addr", "struct S { int a:3; }; int main(void){ struct S s={0}; int *p = &s.a; return *p; }"),
            ("sizeof", "struct S { int a:3; }; int main(void){ struct S s={0}; return (int)sizeof(s.a); }"),
            ("offsetof", "#include <stddef.h>\nstruct S { int a:3; }; int main(void){ return (int)offsetof(struct S, a); }"),
        ]:
            bf = os.path.join(td, f"bad_{name}.c")
            with open(bf, "w", encoding="utf-8") as f:
                f.write(bad)
            r = subprocess.run([sys.executable, str(CPYAST), bf], capture_output=True, text=True)
            assert r.returncode != 0, f"expected compile error for {name}"


def test_libc_and_stdarg() -> None:
    code = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <ctype.h>
#include <errno.h>

static int sum_va(int n, ...) {
    va_list ap, cp;
    va_start(ap, n);
    va_copy(cp, ap);
    int s = 0;
    for (int i = 0; i < n; i++) s += va_arg(ap, int);
    int first = va_arg(cp, int);
    va_end(cp);
    va_end(ap);
    return s * 100 + first;
}

static int my_fmt(char *buf, size_t n, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int r = vsnprintf(buf, n, fmt, ap);
    va_end(ap);
    return r;
}

static int cmp_int(const void *a, const void *b) {
    int x = *(const int *)a, y = *(const int *)b;
    return (x > y) - (x < y);
}

int main(void) {
    printf("va=%d\n", sum_va(4, 3, 5, 7, 9));
    char buf[64];
    int r = my_fmt(buf, sizeof(buf), "[%s:%d:%.2f]", "ok", 42, 3.5);
    printf("vsn=%d '%s'\n", r, buf);

    int a = 0, b = 0, pos = 0;
    double d = 0.0;
    char w[32];
    int n = sscanf("  -17 0x1a 2.25 hello!%n", "%d %i %lf %5[a-z]%n", &a, &b, &d, w, &pos);
    printf("sscanf=%d a=%d b=%d d=%.2f w=%s pos=%d\n", n, a, b, d, w, pos);

    char *end = NULL;
    errno = 0;
    long v1 = strtol("  -0x20xyz", &end, 0);
    printf("strtol=%ld rem=%s e=%d\n", v1, end, errno);
    unsigned long v2 = strtoul("12345abc", &end, 10);
    printf("strtoul=%lu rem=%s\n", v2, end);
    double v3 = strtod("  -1.5e2tail", &end);
    printf("strtod=%.1f rem=%s\n", v3, end);

    const char *s = "alpha/beta/gamma";
    printf("strrchr=%s\n", strrchr(s, '/'));
    printf("cspn=%zu spn=%zu pbrk=%s\n", strcspn(s, "/"), strspn("aaabbb", "a"), strpbrk(s, "bg"));
    void *mc = memchr(s, 'b', 10);
    printf("memchr=%ld\n", mc ? (long)((const char *)mc - s) : -1L);
    char cat[32] = "hi";
    strncat(cat, "_world_extra", 6);
    printf("strncat=%s\n", cat);
    char *dup = strdup("cloned");
    printf("strdup=%s\n", dup);
    free(dup);

    int arr[5] = { 2, 5, 9, 14, 21 };
    int key = 14, miss = 10;
    int *f1 = (int *)bsearch(&key, arr, 5, sizeof(int), cmp_int);
    int *f2 = (int *)bsearch(&miss, arr, 5, sizeof(int), cmp_int);
    printf("bsearch=%d,%d llabs=%lld\n", f1 ? *f1 : -1, f2 ? *f2 : -1, llabs(-9000000000LL));
    const char *env = getenv("CPYAST_TEST_VAR");
    printf("env=%s\n", env ? env : "(null)");

    printf("ct=%d%d%d%d%d%d\n",
           !!isxdigit('f'), !!ispunct('!'), !!isprint(' '),
           !!isgraph(' '), !!iscntrl('\n'), !!isblank('\t'));

    int c1 = fgetc(stdin);
    ungetc(c1, stdin);
    char line[32];
    char *got = fgets(line, sizeof(line), stdin);
    printf("stdin='%s' eof=%d\n", got ? line : "", feof(stdin));
    return 0;
}
"""
    g_out, c_out = _run_both(code, stdin="first line\nsecond", env_extra={"CPYAST_TEST_VAR": "hello_env"})
    assert g_out == c_out, f"libc/stdarg mismatch:\nGCC:\n{g_out}\nCPY:\n{c_out}"


def test_file_seek_and_tell() -> None:
    with tempfile.TemporaryDirectory() as td:
        data_path = os.path.join(td, "sample.txt")
        code = f"""
#include <stdio.h>
int main(void) {{
    FILE *f = fopen("{data_path}", "w+");
    fputs("abcdef\\n12345\\n", f);
    fflush(f);
    long endpos = ftell(f);
    rewind(f);
    char l1[16];
    fgets(l1, sizeof(l1), f);
    fseek(f, 2, SEEK_SET);
    int c = fgetc(f);
    ungetc(c, f);
    int c2 = fgetc(f);
    fclose(f);
    printf("end=%ld l1=%s c=%c%c\\n", endpos, l1, c, c2);
    return 0;
}}
"""
        g_out, c_out = _run_both(code)
        assert g_out == c_out, f"file seek mismatch:\nGCC:\n{g_out}\nCPY:\n{c_out}"


def test_multifile_and_standalone() -> None:
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, "common.h"), "w", encoding="utf-8") as f:
            f.write("typedef struct { int x; int y; } Pt;\nextern int shared_counter;\nint from_b(Pt p);\n")
        with open(os.path.join(td, "a.c"), "w", encoding="utf-8") as f:
            f.write(
                '#include <stdio.h>\n#include "common.h"\n'
                "#define MAGIC 10\nstatic int local_val = 7;\n"
                "static int helper(int k) { return k + local_val + MAGIC; }\n"
                "int shared_counter = 100;\n"
                "int main(void) {\n"
                "    Pt p = { 3, 4 };\n"
                '    int a = helper(5); int b = from_b(p); printf("a=%d b=%d shared=%d\\n", a, b, shared_counter);\n'
                "    return 0;\n}\n"
            )
        with open(os.path.join(td, "b.c"), "w", encoding="utf-8") as f:
            f.write(
                '#include "common.h"\n#define MAGIC 200\nstatic int local_val = 50;\n'
                "static int helper(int k) { int local_val = 1; return k + local_val + MAGIC; }\n"
                "static int get_static(void) { return local_val; }\n"
                "int from_b(Pt p) { shared_counter += p.x + p.y; return helper(p.x) + get_static(); }\n"
            )
        ac, bc = os.path.join(td, "a.c"), os.path.join(td, "b.c")
        gbin, outpy = os.path.join(td, "ab"), os.path.join(td, "ab.py")
        subprocess.check_call(["gcc", "-O0", ac, bc, "-o", gbin])
        g_out = subprocess.check_output([gbin], text=True)
        c_out = subprocess.check_output([sys.executable, str(CPYAST), "--run", ac, bc], text=True)
        clean_env = {"PATH": os.environ.get("PATH", ""), "CPYAST_FLOAT_BACKEND": "struct"}
        # Default -o is standalone (amalgamation) and runs without PYTHONPATH
        subprocess.check_call([sys.executable, str(CPYAST), ac, bc, "-o", outpy], env=clean_env)
        def_out = subprocess.check_output([sys.executable, "-I", outpy], cwd="/tmp", env=clean_env, text=True)
        # Explicit --standalone (compatibility)
        outpy_st = os.path.join(td, "ab_st.py")
        subprocess.check_call([sys.executable, str(CPYAST), "--standalone", ac, bc, "-o", outpy_st], env=clean_env)
        st_out = subprocess.check_output([sys.executable, "-I", outpy_st], cwd="/tmp", env=clean_env, text=True)
        # Default stdout is also standalone
        stdout_py = subprocess.check_output([sys.executable, str(CPYAST), ac, bc], env=clean_env, text=True)
        outpy_so = os.path.join(td, "ab_so.py")
        with open(outpy_so, "w", encoding="utf-8") as f:
            f.write(stdout_py)
        so_out = subprocess.check_output([sys.executable, "-I", outpy_so], cwd="/tmp", env=clean_env, text=True)
        assert g_out == c_out == def_out == st_out == so_out, (
            f"multifile/standalone mismatch: {g_out!r} vs {c_out!r} vs {def_out!r} vs {st_out!r} vs {so_out!r}"
        )
        # Explicit --use-rt imports external cpyast.rt instead of embedding runtime
        outpy_rt = os.path.join(td, "ab_rt.py")
        subprocess.check_call([sys.executable, str(CPYAST), "--use-rt", ac, bc, "-o", outpy_rt], env=clean_env)
        rt_code = open(outpy_rt, encoding="utf-8").read()
        assert "from cpyast.rt import" in rt_code and "standalone bundle" not in rt_code
        rt_env = dict(clean_env, PYTHONPATH=str(CPYAST.parent))
        rt_out = subprocess.check_output([sys.executable, outpy_rt], cwd="/tmp", env=rt_env, text=True)
        assert rt_out == g_out


def main() -> int:
    tests = [
        test_float_backends,
        test_bitfields,
        test_libc_and_stdarg,
        test_file_seek_and_tell,
        test_multifile_and_standalone,
    ]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"ALL {len(tests)}/{len(tests)} OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

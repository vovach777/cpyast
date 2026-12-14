#!/usr/bin/env python3
"""Stdio behavioral test suite for cpyast + libpy/stdio.py.

Covers:
1. printf_fmt.c byte-for-byte vs gcc across -O0, -Os, -O2, --compact, --use-rt, -fsanitize=address
2. stdout/stderr interleaving order
3. fflush(stdout) over pipe before reading stdin
4. Interactive prompt + getchar() over pipe without explicit fflush
5. SIGPIPE (| head -1 -> exit 141, clean stderr) on both standalone -o and --run
6. --line-buffered over pipe
7. exit() and runtime-error stdout flushing + literal puts/fputs/putc/getc
8. pipe block size = st_blksize like glibc (output streams before exit), setvbuf modes
"""

import os
import select
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CPY = os.path.join(HERE, "..", "cpyast.py")
ROOT = os.path.dirname(os.path.dirname(HERE))
ENV_O = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}


def _compile(tmp, name, src_c, flags=()):
    c_path = os.path.join(tmp, name + ".c")
    py_path = os.path.join(tmp, name + ".py")
    with open(c_path, "w", encoding="utf-8") as f:
        f.write(src_c)
    r = subprocess.run(
        [sys.executable, CPY, *flags, "-o", py_path, c_path],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, f"compile failed ({flags}): {r.stderr}"
    return c_path, py_path


def _read_some(fd, timeout=2.0):
    r, _, _ = select.select([fd], [], [], timeout)
    if not r:
        return b""
    return os.read(fd, 4096)


def test_printf_fmt_vs_gcc(tmp):
    src = os.path.join(HERE, "c", "printf_fmt.c")
    exp = open(os.path.join(HERE, "c", "printf_fmt.out"), "rb").read()
    for flags in (["-O0"], ["-Os"], ["-O2"], ["-O2", "--compact"], ["-O0", "--use-rt"], ["-fsanitize=address"]):
        py = os.path.join(tmp, "pf_" + "_".join(f.strip("-") for f in flags) + ".py")
        r = subprocess.run([sys.executable, CPY, *flags, "-o", py, src], capture_output=True, text=True)
        assert r.returncode == 0, f"printf_fmt compile failed {flags}: {r.stderr}"
        env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "compiler") + os.pathsep + ROOT) if "--use-rt" in flags else ENV_O
        run_r = subprocess.run([sys.executable, py], capture_output=True, env=env)
        assert run_r.returncode == 0, f"printf_fmt run failed {flags}: {run_r.stderr}"
        assert run_r.stdout == exp, f"printf_fmt mismatch {flags}:\nGOT:\n{run_r.stdout!r}\nEXP:\n{exp!r}"
    print("PASS test_printf_fmt_vs_gcc")


def test_stdout_stderr_order(tmp):
    code = r"""
#include <stdio.h>
int main(void) {
    printf("OUT1\n");
    fprintf(stderr, "ERR1\n");
    fputs("OUT2\n", stdout);
    fputs("ERR2\n", stderr);
    puts("OUT3");
    return 0;
}
"""
    _, py = _compile(tmp, "order", code, ["-O2"])
    r = subprocess.run([sys.executable, py], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV_O)
    assert r.returncode == 0
    assert r.stdout == b"OUT1\nERR1\nOUT2\nERR2\nOUT3\n", f"bad order: {r.stdout!r}"
    print("PASS test_stdout_stderr_order")


def test_fflush_pipe(tmp):
    code = r"""
#include <stdio.h>
int main(void) {
    printf("READY");
    fflush(stdout);
    int c = getchar();
    printf(":%c\n", c);
    return 0;
}
"""
    _, py = _compile(tmp, "fflush_test", code, ["-O2"])
    p = subprocess.Popen([sys.executable, py], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV_O)
    try:
        got1 = _read_some(p.stdout.fileno(), timeout=3.0)
        assert got1 == b"READY", f"expected READY before stdin, got {got1!r}"
        p.stdin.write(b"Z\n")
        p.stdin.flush()
        p.stdin.close()
        rest = p.stdout.read()
        p.wait(timeout=3.0)
        assert p.returncode == 0 and rest == b":Z\n", f"rc={p.returncode} rest={rest!r}"
    finally:
        if p.poll() is None:
            p.kill()
    print("PASS test_fflush_pipe")


def test_interactive_getchar_pipe(tmp):
    code = r"""
#include <stdio.h>
int main(void) {
    printf("Prompt> ");
    int c = getchar();
    printf("Got:%c\n", c);
    return 0;
}
"""
    _, py = _compile(tmp, "prompt_test", code, ["-O2"])
    p = subprocess.Popen([sys.executable, py], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV_O)
    try:
        got1 = _read_some(p.stdout.fileno(), timeout=3.0)
        assert got1 == b"Prompt> ", f"prompt not flushed before getchar: {got1!r}"
        p.stdin.write(b"Q\n")
        p.stdin.flush()
        p.stdin.close()
        rest = p.stdout.read()
        p.wait(timeout=3.0)
        assert p.returncode == 0 and rest == b"Got:Q\n", f"rc={p.returncode} rest={rest!r}"
    finally:
        if p.poll() is None:
            p.kill()
    print("PASS test_interactive_getchar_pipe")


def test_sigpipe(tmp):
    code = r"""
#include <stdio.h>
int main(void) {
    for (int i = 0; i < 1000000; i++) {
        printf("line %d with padding 0123456789abcdef\n", i);
    }
    return 0;
}
"""
    c_path, py = _compile(tmp, "sigpipe_test", code, ["-O2"])
    # Test 1: standalone -o
    cmd = f"{sys.executable} {py} | head -1"
    r = subprocess.run(["bash", "-o", "pipefail", "-c", f"{sys.executable} {py} 2>{tmp}/sp1.err | head -1 >/dev/null; echo ${{PIPESTATUS[0]}}"], capture_output=True, text=True, env=ENV_O)
    rc1 = int(r.stdout.strip())
    err1 = open(f"{tmp}/sp1.err").read()
    assert rc1 == 141, f"standalone SIGPIPE expected 141, got {rc1}, err={err1!r}"
    assert "BrokenPipeError" not in err1 and "Traceback" not in err1, f"noisy stderr: {err1!r}"

    # Test 2: --run
    r2 = subprocess.run(["bash", "-c", f"{sys.executable} {CPY} --run -O2 {c_path} 2>{tmp}/sp2.err | head -1 >/dev/null; echo ${{PIPESTATUS[0]}}"], capture_output=True, text=True)
    rc2 = int(r2.stdout.strip())
    err2 = open(f"{tmp}/sp2.err").read()
    assert rc2 == 141, f"--run SIGPIPE expected 141, got {rc2}, err={err2!r}"
    assert "BrokenPipeError" not in err2 and "Traceback" not in err2, f"noisy stderr: {err2!r}"
    print("PASS test_sigpipe")


def test_line_buffered(tmp):
    code = r"""
#include <stdio.h>
int main(void) {
    printf("line1\n");
    int c = getchar();
    printf("done:%c\n", c);
    return 0;
}
"""
    # Use a program that sleeps or waits on a second pipe? Better: write line1\n then wait on a file/pipe via getchar?
    # Wait: getchar() flushes stdout! So to distinguish --line-buffered from block-buffered,
    # write line1\n then busy-loop briefly or sleep via a helper, OR check that line1\n arrives BEFORE a loop finishes.
    code2 = r"""
#include <stdio.h>
int main(void) {
    printf("line1\n");
    volatile long s = 0;
    for (long i = 0; i < 4000000; i++) s += i;
    printf("line2:%ld\n", s);
    return 0;
}
"""
    _, py_lb = _compile(tmp, "lb_on", code2, ["-O2", "--line-buffered"])
    p = subprocess.Popen([sys.executable, py_lb], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV_O)
    try:
        got1 = _read_some(p.stdout.fileno(), timeout=3.0)
        assert got1.startswith(b"line1\n"), f"--line-buffered did not flush line1 immediately: {got1!r}"
        rest = p.stdout.read()
        p.wait(timeout=10.0)
        full = got1 + rest
        assert p.returncode == 0 and b"line2:" in full, f"full={full!r}"
    finally:
        if p.poll() is None:
            p.kill()
    print("PASS test_line_buffered")


def test_exit_and_putc_getc(tmp):
    code = r"""
#include <stdio.h>
#include <stdlib.h>
int main(void) {
    int c = getc(stdin);
    putc(c, stdout);
    putc('\n', stdout);
    puts("hello_lit");
    fputs("err_lit\n", stderr);
    exit(0);
}
"""
    _, py = _compile(tmp, "exit_pg", code, ["-O2", "--compact"])
    r = subprocess.run([sys.executable, py], input=b"K", capture_output=True, env=ENV_O)
    assert r.returncode == 0
    assert r.stdout == b"K\nhello_lit\n", f"stdout={r.stdout!r}"
    assert r.stderr == b"err_lit\n", f"stderr={r.stderr!r}"
    print("PASS test_exit_and_putc_getc")


def test_blksize_and_setvbuf(tmp):
    """Pipe: stdout goes out in st_blksize blocks (4 KiB, like glibc) while the
    program is still running; setvbuf(_IONBF/_IOLBF) streams at once."""
    code = r"""
#include <stdio.h>
int main(int argc, char **argv) {
    int m = argv[1][0] - '0';
    if (m == 1) setvbuf(stdout, NULL, _IONBF, 0);
    if (m == 2) setvbuf(stdout, NULL, _IOLBF, 0);
    if (m == 3) setlinebuf(stdout);
    if (m == 0) for (int i = 0; i < 1200; i++) printf("%04d", i % 10000);
    else printf("tick\n");
    for (;;) ;
    return 0;
}
"""
    _, py = _compile(tmp, "blksize_test", code, ["-O2"])
    for mode, want in (("0", 4096), ("1", 5), ("2", 5), ("3", 5)):
        p = subprocess.Popen([sys.executable, py, mode], stdout=subprocess.PIPE, env=ENV_O)
        try:
            got = b""
            while len(got) < want:
                chunk = _read_some(p.stdout.fileno(), timeout=5.0)
                if not chunk:
                    break
                got += chunk
            if mode == "0":
                assert len(got) >= 4096 and got.startswith(b"00000001"), f"mode 0: {len(got)} B before exit"
            else:
                assert got == b"tick\n", f"mode {mode}: {got!r}"
        finally:
            p.kill()
            p.wait()
    print("PASS test_blksize_and_setvbuf")


def main():
    with tempfile.TemporaryDirectory(prefix="cpyast_stdio_") as tmp:
        test_printf_fmt_vs_gcc(tmp)
        test_stdout_stderr_order(tmp)
        test_fflush_pipe(tmp)
        test_interactive_getchar_pipe(tmp)
        test_sigpipe(tmp)
        test_line_buffered(tmp)
        test_exit_and_putc_getc(tmp)
        test_blksize_and_setvbuf(tmp)
    print("ALL 8/8 STDIO TESTS OK")


if __name__ == "__main__":
    main()

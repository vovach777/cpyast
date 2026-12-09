#!/usr/bin/env python3
"""Token-compare cpyast -E with gcc -E -P over the IOCCC winners.

Usage: pp_ioccc_tokens.py CPYAST_PY WINNER_DIR [--jobs N]

System headers are empty stubs on both sides. gcc's object-like predefined
macros are passed to cpyast via -D. __DATE__ and __TIME__ are undefined on
both sides. Whitespace is not compared.
"""
from __future__ import annotations

import collections
import concurrent.futures as cf
import glob
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from cpyast.preprocess import _is_ws, _lex  # noqa: E402

INCLUDE = re.compile(r"^\s*#\s*include\s*<([^>]+)>", re.M)


def pick_source(d: str):
    name = os.path.basename(d)
    for c in (os.path.join(d, "prog.c"), os.path.join(d, name + ".c")):
        if os.path.exists(c):
            return c
    cs = [c for c in glob.glob(os.path.join(d, "*.c")) if ".orig" not in c and ".alt" not in c]
    return cs[0] if len(cs) == 1 else None


def tokens(text: str) -> list[str]:
    return [t for t in _lex(text) if not _is_ws(t) and t != "\n"]


def gcc_defines() -> list[str]:
    r = subprocess.run(["gcc", "-dM", "-E", "-P", "-x", "c", "/dev/null"], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        if not line.startswith("#define "):
            continue
        rest = line[len("#define "):]
        name, _, val = rest.partition(" ")
        if "(" in name or name in ("__DATE__", "__TIME__", "__FILE__", "__LINE__"):
            continue
        out.append(name if val == "" else f"{name}={val}")
    return out


def stub_tree(root: str, stub: str) -> None:
    names = set()
    for dirpath, _, files in os.walk(root):
        for fn in files:
            if not fn.endswith(".c"):
                continue
            try:
                text = open(os.path.join(dirpath, fn), encoding="latin-1").read()
            except OSError:
                continue
            text = text.replace("\\\n", "").replace("\\\r\n", "")
            names.update(INCLUDE.findall(text))
    names.update({"stdio.h", "stdlib.h", "string.h", "math.h", "ctype.h", "stddef.h",
                  "stdint.h", "stdbool.h", "stdarg.h", "assert.h", "limits.h", "float.h",
                  "time.h", "unistd.h", "fcntl.h", "errno.h", "signal.h", "iso646.h"})
    for name in names:
        path = os.path.join(stub, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()


def one(src, cpy, stub, defines):
    gcc = subprocess.run(
        ["gcc", "-E", "-P", "-w", "-I", stub, "-U__DATE__", "-U__TIME__", src],
        capture_output=True, text=True, encoding="latin-1",
    )
    if gcc.returncode != 0:
        err = (gcc.stderr or "").strip().splitlines()
        return "GCC", (err[-1] if err else "gcc -E failed")[:120]
    cmd = [sys.executable, cpy, "-E", "-I", stub, "-U__DATE__", "-U__TIME__"]
    cmd += ["-D" + d for d in defines]
    cmd.append(src)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="latin-1")
    if r.returncode != 0:
        err = [l for l in (r.stderr or "").splitlines() if "error" in l.lower()]
        msg = err[0] if err else ((r.stderr or "").strip().splitlines() or ["error"])[-1]
        msg = re.sub(r"^\S+?:\d+:\d+:\s*", "", msg)
        return "CERR", msg[:140]
    a, b = tokens(gcc.stdout), tokens(r.stdout)
    if a == b:
        return "MATCH", ""
    n = min(len(a), len(b))
    i = next((k for k in range(n) if a[k] != b[k]), n)
    ga = a[i] if i < len(a) else "<end>"
    gb = b[i] if i < len(b) else "<end>"
    return "DIFF", f"{ga} != {gb}"[:140]


def main() -> None:
    cpy, root = sys.argv[1], os.path.abspath(sys.argv[2])
    jobs = int(sys.argv[sys.argv.index("--jobs") + 1]) if "--jobs" in sys.argv else 4
    dirs = [d for d in sorted(glob.glob(os.path.join(root, "[12][0-9][0-9][0-9]", "*"))) if os.path.isdir(d)]
    defines = gcc_defines()
    stub = tempfile.mkdtemp(prefix="ppstub_")
    stub_tree(root, stub)
    work = []
    for d in dirs:
        src = pick_source(d)
        if src:
            work.append((d[len(root) + 1:], src))

    def run(item):
        rel, src = item
        st, msg = one(src, cpy, stub, defines)
        return rel, st, msg

    rows = []
    with cf.ThreadPoolExecutor(jobs) as ex:
        for rel, st, msg in ex.map(run, work):
            rows.append((rel, st, msg))
            print(f"{st:5} {rel}  {msg}")
    c = collections.Counter(st for _, st, _ in rows)
    print(f"entries {len(rows)}  MATCH {c['MATCH']}  DIFF {c['DIFF']}  CERR {c['CERR']}  GCC {c['GCC']}")
    print("\nTop differences:")
    for msg, n in collections.Counter(m for _, st, m in rows if st == "DIFF").most_common(15):
        exs = next(rel for rel, st, m in rows if st == "DIFF" and m == msg)
        print(f"  {n:3d}  {msg}    e.g. {exs}")
    print("\nTop cpyast -E errors:")
    for msg, n in collections.Counter(m for _, st, m in rows if st == "CERR").most_common(12):
        exs = next(rel for rel, st, m in rows if st == "CERR" and m == msg)
        print(f"  {n:3d}  {msg}    e.g. {exs}")


if __name__ == "__main__":
    main()

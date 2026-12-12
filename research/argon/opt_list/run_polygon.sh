#!/usr/bin/env bash
# Reproducible optimization polygon for cpyast (--no-asan) + opt_list.py.
# Usage:
#   ./run_polygon.sh            # palic89 round-trip, negative test, and benchmark
#   ./run_polygon.sh --palic89  # same as default
#   ./run_polygon.sh --corpus   # run opt_list.py over all compiler/tests/cases.json
#   ./run_polygon.sh --all      # run both palic89 polygon and full corpus
#
# All generated artifacts are written to a temporary directory and cleaned up
# on exit, leaving the git working tree untouched.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
CPYAST="$REPO_ROOT/compiler/cpyast.py"
OPT_LIST="$SCRIPT_DIR/opt_list.py"
PALIC_C="$SCRIPT_DIR/palic89_file.c"
IMG_DIR="$REPO_ROOT/compiler/tests/img"

MODE="${1:---palic89}"
case "$MODE" in
  --palic89|--corpus|--all) ;;
  -h|--help)
    sed -n '2,8p' "$0"
    exit 0
    ;;
  *)
    echo "Unknown option: $MODE (use --palic89, --corpus, or --all)" >&2
    exit 2
    ;;
esac

TMP_DIR="$(mktemp -d -t cpyast_opt_polygon.XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT

export PYTHONPATH="$REPO_ROOT/compiler"

run_palic89() {
  echo "=== [1/4] Build gcc reference and compile with cpyast ==="
  gcc -O2 -Wall -Wextra -o "$TMP_DIR/palic89_gcc" "$PALIC_C"
  python3 "$CPYAST" --no-asan "$PALIC_C" -o "$TMP_DIR/palic89_flat_noasan.py"
  python3 "$CPYAST" "$PALIC_C" -o "$TMP_DIR/palic89_flat_asan.py"
  python3 "$OPT_LIST" "$TMP_DIR/palic89_flat_noasan.py" "$TMP_DIR/palic89_opt_list.py"

  python3 - "$TMP_DIR/palic89_flat_noasan.py" "$TMP_DIR/palic89_opt_list.py" << 'EOF'
import re, sys
for fn in sys.argv[1:]:
    s = open(fn).read()
    u = len(re.findall(r'\b_u[iIfFqQ]\(', s))
    p = len(re.findall(r'\b_p[iIfFqQ]\(', s))
    m = len(re.findall(r'_rt\.(malloc|arr|slot)\(', s))
    print(f"  {fn.split('/')[-1]:26s}: _u*={u:3d}, _p*={p:3d}, _rt.malloc/arr/slot={m:3d}")
EOF

  echo "=== [2/4] Byte-for-byte round-trip verification (all compiler/tests/img/*.ppm) ==="
  for img_path in "$IMG_DIR"/*.ppm; do
    img="$(basename "$img_path")"
    "$TMP_DIR/palic89_gcc" "$img_path" "$TMP_DIR/gcc.p89"
    "$TMP_DIR/palic89_gcc" "$TMP_DIR/gcc.p89" "$TMP_DIR/gcc.ppm"
    cmp "$img_path" "$TMP_DIR/gcc.ppm"

    for label_py in "flat_noasan:$TMP_DIR/palic89_flat_noasan.py" "opt_list:$TMP_DIR/palic89_opt_list.py"; do
      label="${label_py%%:*}"
      pyfile="${label_py#*:}"
      python3 "$pyfile" "$img_path" "$TMP_DIR/${label}.p89"
      cmp "$TMP_DIR/gcc.p89" "$TMP_DIR/${label}.p89"
      python3 "$pyfile" "$TMP_DIR/${label}.p89" "$TMP_DIR/${label}.ppm"
      cmp "$img_path" "$TMP_DIR/${label}.ppm"
    done
    echo "  OK $img: p89=$(wc -c < "$TMP_DIR/gcc.p89")B, ppm=$(wc -c < "$TMP_DIR/gcc.ppm")B"
  done

  echo "=== [3/4] Negative test: invalid signature ==="
  printf "BAD!" > "$TMP_DIR/bad.bin"
  rm -f "$TMP_DIR/bad.out"
  set +e
  python3 "$TMP_DIR/palic89_opt_list.py" "$TMP_DIR/bad.bin" "$TMP_DIR/bad.out" 2>"$TMP_DIR/bad.err"
  rc=$?
  set -e
  echo "  bad_sig rc=$rc err='$(cat "$TMP_DIR/bad.err")' out_exists=$(test -f "$TMP_DIR/bad.out" && echo YES || echo NO)"
  test "$rc" -ne 0
  test ! -f "$TMP_DIR/bad.out"

  echo "=== [4/4] Benchmark (1 warmup + 5 runs, min / median in ms) ==="
  python3 - "$TMP_DIR" "$IMG_DIR" << 'EOF'
import os, statistics, subprocess, sys, time

TMP_DIR, IMG_DIR = sys.argv[1], sys.argv[2]
IMAGES = ["extreme_80x80.ppm", "noise_63x65.ppm"]
GCC_BIN = os.path.join(TMP_DIR, "palic89_gcc")

for img in IMAGES:
    subprocess.run([GCC_BIN, os.path.join(IMG_DIR, img), os.path.join(TMP_DIR, f"ref_{img}.p89")], check=True)

def bench_gcc(in_path, out_path, n=5):
    subprocess.run([GCC_BIN, in_path, out_path], check=True)
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        subprocess.run([GCC_BIN, in_path, out_path], check=True)
        times.append((time.perf_counter() - t0) * 1000.0)
    return min(times), statistics.median(times)

def bench_py(mod_path, in_path, out_path, n=5):
    code = f"""
import importlib.util, statistics, time
spec = importlib.util.spec_from_file_location('m', {mod_path!r})
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
argv = ['palic89', {in_path!r}, {out_path!r}]
assert m._rt.run_main(m.f_main, argv, 2) == 0
times = []
for _ in range({n}):
    t0 = time.perf_counter()
    rc = m._rt.run_main(m.f_main, argv, 2)
    t1 = time.perf_counter()
    assert rc == 0
    times.append((t1 - t0) * 1000.0)
print(f"{{min(times):.2f}} {{statistics.median(times):.2f}}")
"""
    out = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    a, b = out.split()
    return float(a), float(b)

variants = [
    ("gcc -O2 (subproc)", None),
    ("flat ABI --asan 24/40", os.path.join(TMP_DIR, "palic89_flat_asan.py")),
    ("flat ABI --no-asan", os.path.join(TMP_DIR, "palic89_flat_noasan.py")),
    ("opt_list --no-asan", os.path.join(TMP_DIR, "palic89_opt_list.py")),
]

for img in IMAGES:
    in_ppm = os.path.join(IMG_DIR, img)
    ref_p89 = os.path.join(TMP_DIR, f"ref_{img}.p89")
    print(f"\n--- {img} ---")
    print(f"{'Variant':24s} | {'Enc min/med (ms)':18s} | {'Dec min/med (ms)':18s}")
    print("-" * 66)
    for label, path in variants:
        out_p89 = os.path.join(TMP_DIR, "b.p89")
        out_ppm = os.path.join(TMP_DIR, "b.ppm")
        if path is None:
            e_min, e_med = bench_gcc(in_ppm, out_p89)
            d_min, d_med = bench_gcc(ref_p89, out_ppm)
        else:
            e_min, e_med = bench_py(path, in_ppm, out_p89)
            d_min, d_med = bench_py(path, ref_p89, out_ppm)
            assert open(out_p89, "rb").read() == open(ref_p89, "rb").read()
            assert open(out_ppm, "rb").read() == open(in_ppm, "rb").read()
        print(f"{label:24s} | {e_min:7.2f} / {e_med:7.2f} | {d_min:7.2f} / {d_med:7.2f}")
EOF
}

run_corpus() {
  echo "=== Corpus verification: compiler/tests/cases.json via cpyast --no-asan + opt_list.py ==="
  python3 - "$REPO_ROOT" "$SCRIPT_DIR" "$TMP_DIR" << 'EOF'
import ast, json, os, subprocess, sys

REPO_ROOT, SCRIPT_DIR, TMP_DIR = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, SCRIPT_DIR)
import opt_list

TESTS = os.path.join(REPO_ROOT, "compiler", "tests")
CPY = os.path.join(REPO_ROOT, "compiler", "cpyast.py")
ENV_O = dict(os.environ, PYTHONPATH=os.path.join(REPO_ROOT, "compiler"))

def run_cmd(cmd, stdin_path, env=None):
    inp = open(os.path.join(TESTS, stdin_path), "rb").read() if stdin_path else b""
    try:
        r = subprocess.run(cmd, input=inp, capture_output=True, timeout=120, cwd=TESTS, env=env)
        return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return "timeout", b"", "timeout"

def check_case(c, rc, out, err):
    if rc == "timeout":
        return "timeout"
    if "expect_err" in c:
        if c["expect_err"] not in err:
            return f"stderr lacks {c['expect_err']!r}; got {err.strip()[:100]!r}"
        if c["expect_rc"] == "nonzero" and rc == 0:
            return "rc 0, expected failure"
        if c["expect_rc"] == 0 and rc != 0:
            return f"rc {rc}, expected 0"
        return None
    exp = open(os.path.join(TESTS, c["expect_out"]), "rb").read()
    if out != exp:
        return f"stdout differs ({len(out)} vs {len(exp)} B); stderr: {err.strip()[:100]!r}"
    if rc != c["expect_rc"]:
        return f"rc {rc}, expected {c['expect_rc']}"
    return None

cases = json.load(open(os.path.join(TESTS, "cases.json")))
compile_skip = []
asan_only_skip = []
passed_opt = []
passed_declined = []
failed = []

for c in cases:
    name = c["name"]
    flags = list(c.get("flags", []))
    if "--no-asan" not in flags:
        flags = ["--no-asan"] + flags
    flat_py = os.path.join(TMP_DIR, f"{name}_flat.py")
    opt_py = os.path.join(TMP_DIR, f"{name}_opt.py")

    r = subprocess.run([sys.executable, CPY, *flags, c["src"], "-o", flat_py],
                       capture_output=True, cwd=TESTS, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        compile_skip.append(name)
        continue

    if "expect_err" in c:
        b_rc, b_out, b_err = run_cmd([sys.executable, flat_py, *c["args"]], c["stdin"], ENV_O)
        if check_case(c, b_rc, b_out, b_err) is not None:
            asan_only_skip.append(name)
            continue

    try:
        res = opt_list.optimize_file(flat_py, opt_py, quiet=True)
    except Exception as e:
        failed.append((name, f"opt_list crash: {e}"))
        continue

    rc, out, err = run_cmd([sys.executable, opt_py, *c["args"]], c["stdin"], ENV_O)
    bad = check_case(c, rc, out, err)
    if bad is not None:
        failed.append((name, bad))
    else:
        if res["inlined"] or res["promoted"]:
            passed_opt.append((name, len(res["inlined"]), res["promoted"]))
        else:
            passed_declined.append(name)

tested = len(passed_opt) + len(passed_declined) + len(failed)
print(f"TOTAL cases.json : {len(cases)}")
print(f"compile_skip     : {len(compile_skip)} ({', '.join(compile_skip)})")
print(f"asan_only_skip   : {len(asan_only_skip)}")
print(f"TESTED (--noasan): {tested}")
print(f"  PASSED (opt)   : {len(passed_opt)}")
print(f"  PASSED (no-op) : {len(passed_declined)}")
print(f"  FAILED         : {len(failed)}")
for n, reason in failed:
    print(f"  FAIL {n}: {reason}")
if failed:
    sys.exit(1)
EOF
}

if [[ "$MODE" == "--palic89" || "$MODE" == "--all" ]]; then
  run_palic89
fi
if [[ "$MODE" == "--corpus" || "$MODE" == "--all" ]]; then
  run_corpus
fi

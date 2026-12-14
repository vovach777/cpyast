#!/usr/bin/env python3
"""libpy/libc.py through cpyast: C programs vs gcc byte for byte (stdout + exit code), several modes.

Run: python3 compiler/tests/test_libc.py   (needs gcc). TZ=UTC for the time.h parts."""
import os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CPY = os.path.join(HERE, "..", "cpyast.py")
CASES = [("libc_basic", b"42 ff -7 2.5 0.25 word Zabcxyz9 tail"),
         ("libc_more", b"Qrest of line\n0x1f 017 tail text\n")]
MODES = [[], ["-O2"], ["--compact"], ["-fsanitize=address"]]


def main():
    env = dict(os.environ, TZ="UTC")
    env.pop("PYTHONPATH", None)
    bad = 0
    with tempfile.TemporaryDirectory() as w:
        for name, stdin in CASES:
            src = os.path.join(HERE, "c", name + ".c")
            exe = os.path.join(w, name)
            subprocess.run(["gcc", "-w", src, "-o", exe], check=True)
            ref = subprocess.run([exe], input=stdin, capture_output=True, env=env)
            for m in MODES:
                py = os.path.join(w, name + ".py")
                subprocess.run([sys.executable, CPY, *m, src, "-o", py], check=True, env=env)
                got = subprocess.run([sys.executable, py], input=stdin, capture_output=True, env=env)
                ok = got.stdout == ref.stdout and got.returncode == ref.returncode
                bad += not ok
                print("PASS" if ok else "FAIL", name, " ".join(m) or "-O0")
                if not ok:
                    print("  want", ref.stdout[:300], ref.returncode)
                    print("  got ", got.stdout[:300], got.returncode, got.stderr[-300:])
    print("ALL OK" if not bad else f"{bad} FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

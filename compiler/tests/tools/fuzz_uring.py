#!/usr/bin/env python3
"""Differential fuzz of unsigned arithmetic: random expressions over unsigned int / unsigned long long,
gcc vs cpyast. No UB by construction: operands are unsigned (no int promotion), shift counts are masked
below the width, divisors are forced odd. Each seed writes one C file with K expressions.

Usage: fuzz_uring.py CPYAST_PY SEEDS K      e.g. fuzz_uring.py compiler/cpyast.py 20 300
       FUZZ_SKIP='?:,cast' leaves those operators out.
Prints one line per seed and 'ALL SAME' at the end, or the first differing expression.
"""
import os, random, subprocess, sys, tempfile

T = {32: 'unsigned', 64: 'unsigned long long'}
FMT = {32: '%u', 64: '%llu'}
VARS = {32: ['a', 'b', 'c'], 64: ['x', 'y', 'z']}
OPS = ['+', '-', '*', '*', '*', '&', '|', '^', '~', 'neg', '<<', '>>', '/', '%', 'cmp', 'cast', 'narrow', '?:']
SKIP = set(os.environ.get('FUZZ_SKIP', '').split(','))         # e.g. FUZZ_SKIP='?:' to look past a known bug


def leaf(w, r):
    k = r.random()
    if k < 0.6:
        return r.choice(VARS[w])
    if k < 0.8:
        return '(%s)%s' % (T[w], r.choice(VARS[96 - w]))          # other width, converted
    v = r.choice([0, 1, 2, 3, 7, 255, 65535, 2**31 - 1, 2**31, 2**32 - 1, 2**63, 2**64 - 1, r.getrandbits(w)])
    return '((%s)%du%s)' % (T[w], v & (2**w - 1), 'll' if w == 64 else '')


def expr(w, d, r):
    if d == 0 or r.random() < 0.15:
        return leaf(w, r)
    op = r.choice([o for o in OPS if o not in SKIP])
    A = lambda: expr(w, d - 1, r)
    if op == '~':
        return '(~%s)' % A()
    if op == 'neg':
        return '(-%s)' % A()
    if op in ('<<', '>>'):
        return '(%s %s (%s & %du))' % (A(), op, A(), w - 1)
    if op in ('/', '%'):
        return '(%s %s (%s | 1u))' % (A(), op, A())
    if op == 'cmp':
        return '((%s)(%s %s %s))' % (T[w], A(), r.choice(['<', '>', '<=', '>=', '==', '!=']), A())
    if op == 'cast':                                              # through the other width and back
        return '((%s)(%s)%s)' % (T[w], T[96 - w], expr(96 - w, d - 1, r))
    if op == 'narrow':                                            # through uint8/uint16, explicit cast back
        return '((%s)(%s)%s)' % (T[w], r.choice(['unsigned char', 'unsigned short']), A())
    if op == '?:':
        return '(%s ? %s : %s)' % (A(), A(), A())
    return '(%s %s %s)' % (A(), op, A())


def program(seed, K=300):
    r = random.Random(seed)
    lines = ['#include <stdio.h>', 'int main(void){',
             '  volatile unsigned a = %du, b = %du, c = %du;' % tuple(r.getrandbits(32) for _ in range(3)),
             '  volatile unsigned long long x = %dull, y = %dull, z = %dull;' % tuple(r.getrandbits(64) for _ in range(3))]
    for i in range(K):
        w = r.choice([32, 64])
        lines.append('  printf("%d %s\\n", (%s)%s);' % (i, FMT[w], T[w], expr(w, r.randint(1, 5), r)))
        if r.random() < 0.2:                                      # store, then reuse: landing in the middle
            v = r.choice(VARS[w])
            lines.append('  %s = %s;' % (v, expr(w, 3, r)))
    lines += ['  return 0;', '}']
    return '\n'.join(lines) + '\n'


def main():
    CPY, SEEDS, K = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    tmp = tempfile.mkdtemp()
    for s in range(SEEDS):
        src = os.path.join(tmp, 'f%d.c' % s)
        open(src, 'w').write(program(s, K))
        subprocess.run(['gcc', '-w', '-O0', src, '-o', src + '.bin'], check=True)
        g = subprocess.run([src + '.bin'], capture_output=True, text=True).stdout.splitlines()
        p = subprocess.run([sys.executable, CPY, src, '--run'], capture_output=True, text=True)
        c = p.stdout.splitlines()
        if g != c:
            for i, (gl, cl) in enumerate(zip(g, c + [''] * len(g))):
                if gl != cl:
                    print('seed %d line %d: gcc %r cpyast %r; source %s' % (s, i, gl, cl, src))
                    print(p.stderr[-500:])
                    sys.exit(1)
        print('seed %d: %d values same' % (s, len(g)))
    print('ALL SAME')


if __name__ == '__main__':
    main()

# cpyast — C99 → Python `ast`

A C compiler for a Python-only sandbox: [pycparser](https://github.com/eliben/pycparser) front end, own preprocessor, Python `ast` back end (`compile`/`exec`, or `ast.unparse` to a standalone `.py`). Sister project of [otcc_py](https://github.com/vovach777/otcc_py) (Bellard-style single pass); same integer and memory model, different front end.

```
cd compiler
python3 cpyast.py --run prog.c -- args          # compile and run
python3 cpyast.py prog.c -o prog.py             # standalone .py (cpyast/ must be on sys.path)
python3 cpyast.py -E prog.c                     # preprocess only
python3 tests/run.py                            # regression suite: PASS n/m
```

Flags: `--trap` (check every signed operation), `--no-asan`, `-mlong=32|64`, `--float-eval=double`, `-D/-U/-I`.
Requirements: CPython 3.10+, pycparser 2.21+ (2.21, 3.11 and 3.12 are tested), NumPy 2 for programs that use `float`.

## Model

- **Signed integers** are Python `int` (bigint): arithmetic never overflows; a value that does not fit its C type when it *lands* (assignment, store, argument, return) is a runtime error. `--trap` checks every operation instead.
- **Unsigned integers** live in a 2¹⁵⁰ ring and are reduced to their width at observation points (compare, divide, shift right, print, store). Explicit casts wrap silently.
- **Memory**: one byte block per object (`bytearray` + typed `memoryview`); pointers are block + offset, the sign of the absolute index is always checked, Python's `IndexError` covers the upper bound; ASan-style use-after-free and leak reports (`--no-asan` turns them off).
- **`double`** is Python `float`; **`float`** is `numpy.float32`, rounded after every operation like gcc on x86-64; IEEE bytes in memory; C promotions, not NumPy's.
- C89/C99 core: struct/union/enum with x86-64 layout, switch, goto (structured exits, otherwise a per-function state machine), function pointers, K&R, initializers incl. designators and brace elision; canonical `for` loops become `for … in range`.

## Layout

| path | what |
|---|---|
| `compiler/` | the compiler (`cpyast/`: `preprocess.py`, `compile.py`, `rt.py`, `headers.py`, `cli.py`) |
| `compiler/tests/` | regression suite, generated: C programs, gcc reference output, `run.py`; `tools/pp_ioccc_tokens.py` compares the preprocessor with `gcc -E` on IOCCC |
| `research/claude/suite/` | suite source: probes by topic and `make_suite.py` (needs gcc and an otcc_py checkout for palic89) |
| `stand/` | web playground UI (TanStack Start) over `cpyast.py --json` |

Not yet: most of the C library beyond stdio output, string, stdlib basics and math (`scanf`, `fgets`, `stdin`, `time.h`, `unistd.h`, …).

Compiler written by Grok (xAI) with [vovach777](https://github.com/vovach777), December 2026; spec, test suite and checks by Claude.

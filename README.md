# cpyast — C99 → Python `ast`

A C compiler for a Python-only sandbox: [pycparser](https://github.com/eliben/pycparser) front end, own preprocessor, Python `ast` back end (`compile`/`exec`, or `ast.unparse` to a standalone `.py`). Sister project of [otcc_py](https://github.com/vovach777/otcc_py) (Bellard-style single pass); unified flat ABI (`any-cpython-any-f64`) and CLI syntax.

```
cd compiler
python3 cpyast.py --run prog.c -- args          # compile and run
python3 cpyast.py prog.c -o prog.py             # write .py (default: stdout)
python3 cpyast.py -fsanitize=address prog.c     # enable ASan/LSan checks
python3 cpyast.py -E prog.c                     # preprocess only
python3 tests/run.py                            # regression suite: PASS n/m
```

Requirements: CPython 3.10+, pycparser 2.21+ (stdlib `struct` for `float32`, no NumPy required).

## CLI Options

Fast mode (no memory sanitizer, `-O0`) is the default. Unknown options print an error with `--help` hint and exit with code `2`.

| Option | Description | Aliases |
|---|---|---|
| `file.c ...` / `-` | Input C source file(s); `-` reads from `stdin` | — |
| `-o FILE` | Write generated Python to `FILE` (default: `stdout`) | `-oFILE` |
| `--run` | Compile and run immediately (program args after `--`) | — |
| `-E` | Preprocess only | — |
| `--src NAME` | Filename for diagnostics when reading `stdin` | — |
| `-fsanitize=address` | Enable ASan/LSan memory checks (default: OFF) | `--asan` |
| `--no-asan` | Disable memory checks (default, compatibility) | — |
| `-ftrapv` | Trap signed integer overflow and invalid shifts | `--trap` |
| `-O0` | No optimization passes (default) | — |
| `-O1` | Hoist typed `memoryview`s (`opt_views`, fast mode) | `-O` |
| `-O2` | `opt_list` (inlining + `list` promotion) + `opt_views` | — |
| `--no-inline` | Disable function inlining in `-O2` | — |
| `--float-eval=float\|double` | Floating-point evaluation precision (default: `float`) | — |
| `-mlong=32\|64` | Size of C `long` in bits (default: `64`) | — |
| `--heap=MiB`, `--stack=MiB`, `--mem-reserve=MiB` | Accepted with warning (`bytearray` heap grows on demand) | — |
| `-D NAME[=V]`, `-U NAME`, `-I DIR` | Preprocessor macro/include controls (attached or separated) | — |
| `-Wall`, `--pedantic`, `-Werror` | Accepted for CLI compatibility | `--Werror` |
| `--standalone` | Embed `cpyast` runtime into generated `.py` (default, compatibility) | — |
| `--use-rt` | Import external `cpyast.rt` instead of embedding runtime | — |
| `--strip`, `--compact`, `--line-buffered`, `--indent=N` | Accepted for CLI compatibility | — |
| `-c`, `--mod NAME`, `--emit-rt` | Reserved for separate module linking (not yet implemented) | — |
| `-h` | Show help and exit | `--help` |
| `--version` | Show version and ABI triplet (`any-cpython-any-f64`) | — |

## Model

- **Signed integers** are Python `int` (bigint): arithmetic never overflows; a value that does not fit its C type when it *lands* (assignment, store, argument, return) is a runtime error. `-ftrapv` / `--trap` checks every operation instead.
- **Unsigned integers** live in a 2¹⁵⁰ ring and are reduced to their width at observation points (compare, divide, shift right, print, store). Explicit casts wrap silently.
- **Memory (`any-cpython-any-f64`)**: flat `bytearray` heap with exact growth (`extend(bytes(d))`) and a 42-view typed `memoryview` registry in default fast mode; `-fsanitize=address` / `--asan` switches to tagged 24/40 per-block `bytearray` + per-block `memoryview`s with bounds, UAF, RO, and leak checks.
- **`double`** is Python `float`; **`float`** is rounded to IEEE binary32 via stdlib `struct` after every operation.
- C89/C99 core: struct/union/enum with x86-64 layout, switch, goto (structured exits, otherwise a per-function state machine), function pointers, K&R, initializers incl. designators and brace elision; canonical `for` loops become `for … in range`.

## Layout

| path | what |
|---|---|
| `compiler/` | the compiler (`cpyast/`: `preprocess.py`, `compile.py`, `rt.py`, `headers.py`, `cli.py`) |
| `compiler/tests/` | regression suite, generated: C programs, gcc reference output, `run.py`; `tools/pp_ioccc_tokens.py` compares the preprocessor with `gcc -E` on IOCCC |
| `research/claude/suite/` | suite source: probes by topic and `make_suite.py` (needs gcc and an otcc_py checkout for palic89) |
| `research/argon/opt_list/` | `opt_list.py`, `opt_views.py`, `palic89_file.c`, and reproducible `run_polygon.sh` |
| `stand/` | web playground UI (TanStack Start) over `cpyast.py --json` |
| `libpy/` | **LibPy** -- the C runtime shared by cpyast, otcc_py and pcc: `stdio.py` (printf core, buffering, FILE*), `libc.py` (scanf, `time.h`, `unistd.h`/`fcntl.h` passed to `os`/`time`, strto*, qsort, ...), `libm.py` (C99/glibc math with errno), `alloc.py` (TLSF heap), `process.py` (one runtime per process for dynamic linking), `bundle.py` (tree-shaker for single-file builds) |

C library pass-throughs (`libpy/libc.py`) follow glibc where it shows: `write()` bypasses the stdout buffer, `_exit()` loses it, `struct tm`/`timeval`/`timespec` have the LP64 glibc layout, scanf returns EOF only on input failure before the first conversion. Test: `python3 compiler/tests/test_libc.py` (gcc vs cpyast in four modes). Not yet: `fork`/`exec`/`pipe`, `signal`, `setjmp`, `sys/stat.h`, `mmap`.

Compiler written by Grok (xAI) with [vovach777](https://github.com/vovach777), December 2026; spec, test suite and checks by Claude.

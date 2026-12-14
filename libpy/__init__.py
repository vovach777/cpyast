"""LibPy — unified Python C runtime for otcc_py, cpyast, and pcc.

Components:
- `libpy.stdio`: C stdio (printf formatter, FILE* buffering, raw fd I/O)
- `libpy.libc`: C libc pass-throughs (scanf, time.h, unistd/fcntl, strings)
- `libpy.libm`: C99/glibc x86-64 math library (+-0, +-inf, NaN, errno)
- `libpy.alloc`: TLSF O(1) heap allocator with immediate coalescing
- `libpy.process`: process-wide shared runtime singleton via sys.modules
- `libpy.bundle`: single-file tree-shaker for standalone .py builds
"""

from .alloc import TLSFHeap
from .libc import CLOCKS_PER_SEC, TM_SIZE, Libc, LongJmp
from .libm import EDOM, ERANGE, Libm
from .process import FlatMemory, ProcessRuntime, get_runtime, reset_runtime
from .stdio import BUF_SIZE, FileObj, Stdio, format_c, format_parsed, parse_fmt

__all__ = [
    "BUF_SIZE",
    "CLOCKS_PER_SEC",
    "EDOM",
    "ERANGE",
    "FileObj",
    "FlatMemory",
    "Libc",
    "Libm",
    "LongJmp",
    "ProcessRuntime",
    "Stdio",
    "TLSFHeap",
    "TM_SIZE",
    "format_c",
    "format_parsed",
    "get_runtime",
    "parse_fmt",
    "reset_runtime",
]

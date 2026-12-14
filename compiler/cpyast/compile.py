"""Parse C, check a C99 subset, emit a Python ast.Module.

Codegen follows the otcc_py lesson: plain Python locals for scalars that do
not escape, and memoryview-style pointers (see cpyast.rt) only where C needs
an address. A function with no goto and no Duff's device is generated exactly as before.
A forward goto that does not enter a loop, switch, or if is a local flag.
A backward goto, a jump into a loop or switch, or Duff's device is a local
program counter in that function only. Integer rules are the ones in the cpyast spec,
not the otcc dialect: signed values are unbounded until a landing point,
unsigned values stay unbounded too and are reduced to their C width only
where that width is observed. float is np.float32 after every
operation (C promotion, not NumPy's); double is a Python float.
--float-eval=double keeps float in a Python float and rounds only on store.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, field

from pycparser import c_ast, c_parser

from cpyast.preprocess import PP, PreprocessError, preprocess

try:
    from libpy.stdio import parse_fmt as _parse_fmt
except ImportError:
    import os as _os_c
    _libpy_root = _os_c.path.dirname(_os_c.path.dirname(_os_c.path.dirname(_os_c.path.abspath(__file__))))
    if _libpy_root not in sys.path:
        sys.path.insert(0, _libpy_root)
    from libpy.stdio import parse_fmt as _parse_fmt

# ---------------------------------------------------------------------------
# Types


@dataclass(frozen=True)
class Ty:
    kind: str  # void, int, ptr, arr, func, opaque
    bits: int = 0
    signed: bool = True
    rank: int = 0
    name: str = ""
    pointee: Ty | None = None
    length: int | None = None
    ret: Ty | None = None
    params: tuple[Ty, ...] | None = None
    variadic: bool = False
    dim: object | None = None  # C AST dim for VLAs, not compared
    fields: tuple = ()  # (name, ty, offset) for struct/union
    size: int = 0
    align: int = 1

    def pretty(self) -> str:
        if self.kind == "void":
            return "void"
        if self.kind == "int":
            return self.name or "int"
        if self.kind == "float":
            return self.name or "float"
        if self.kind == "ptr":
            return (self.pointee.pretty() if self.pointee else "void") + " *"
        if self.kind == "arr":
            n = "" if self.length is None else str(self.length)
            return f"{self.pointee.pretty() if self.pointee else '?'}[{n}]"
        if self.kind == "struct":
            return "struct " + (self.name or "")
        if self.kind == "union":
            return "union " + (self.name or "")
        if self.kind == "func":
            return "function"
        if self.kind == "opaque":
            return self.name or "struct"
        return self.kind

    def key(self) -> tuple:
        if self.kind == "ptr":
            return ("ptr", self.pointee.key() if self.pointee else ("void",))
        if self.kind == "arr":
            return ("arr", self.length, self.pointee.key() if self.pointee else None)
        if self.kind == "func":
            return (
                "func",
                self.ret.key() if self.ret else None,
                tuple(p.key() for p in (self.params or ())),
                self.variadic,
            )
        if self.kind == "int":
            return ("int", self.signed, self.bits, self.rank, self.name)
        if self.kind == "float":
            return ("float", self.bits, self.name)
        if self.kind in ("struct", "union"):
            return (
                self.kind,
                self.name,
                self.size,
                tuple((f[0], f[1].key(), f[2], f[3] if len(f) > 3 else None) for f in self.fields),
            )
        return (self.kind, self.name)


def same(a: Ty, b: Ty) -> bool:
    return a.key() == b.key()


# ---------------------------------------------------------------------------
# Errors / symbols


class CError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _BB:
    """One straight-line chunk of a function lowered to a program counter."""

    __slots__ = ("stmts", "term", "idn")

    def __init__(self) -> None:
        self.stmts: list[ast.stmt] = []
        self.term: tuple | None = None
        self.idn: int = 0


@dataclass
class Sym:
    name: str
    py: str
    ty: Ty
    kind: str  # local, global, param, func, builtin, static
    escaped: bool = False
    builtin: str | None = None
    defined: bool = False
    init: object | None = None  # C AST init


@dataclass
class LV:
    kind: str  # name | mem
    ty: Ty
    py: str | None = None
    sym: Sym | None = None
    base: ast.expr | None = None
    index: ast.expr | None = None
    bf: tuple[int, int] | None = None


@dataclass
class Scope:
    parent: Scope | None = None
    table: dict[str, Sym] = field(default_factory=dict)

    def lookup(self, name: str) -> Sym | None:
        if name in self.table:
            return self.table[name]
        if self.parent:
            return self.parent.lookup(name)
        return None

    def here(self, name: str) -> Sym | None:
        return self.table.get(name)


# ---------------------------------------------------------------------------
# Result


@dataclass
class Compiled:
    python: str
    module: ast.Module
    preprocessed: str
    main_py: str | None
    main_params: int
    functions: list[str]
    static_functions: set[str] = field(default_factory=set)


# libc pass-throughs to libpy/libc.py: name -> (argument kinds, return kind);
# i int, u unsigned, l long, z size_t, p void *, s char *, d double, v void, * rest as is
LIBC_SIG = {
    "scanf": ("s*", "i"), "fscanf": ("ps*", "i"), "gets": ("s", "s"),
    "time": ("p", "l"), "clock": ("", "l"), "difftime": ("ll", "d"),
    "localtime": ("p", "p"), "gmtime": ("p", "p"), "localtime_r": ("pp", "p"), "gmtime_r": ("pp", "p"),
    "mktime": ("p", "l"), "asctime": ("p", "s"), "ctime": ("p", "s"), "strftime": ("szsp", "z"),
    "gettimeofday": ("pp", "i"), "clock_gettime": ("ip", "i"),
    "write": ("ipz", "l"), "read": ("ipz", "l"), "usleep": ("u", "i"), "sleep": ("u", "u"),
    "nanosleep": ("pp", "i"), "getpid": ("", "i"), "getppid": ("", "i"), "getuid": ("", "u"),
    "geteuid": ("", "u"), "getgid": ("", "u"), "isatty": ("i", "i"), "open": ("si*", "i"),
    "creat": ("su", "i"), "close": ("i", "i"), "lseek": ("ili", "l"), "unlink": ("s", "i"),
    "access": ("si", "i"), "_exit": ("i", "v"), "system": ("s", "i"),
    "strtok": ("ss", "s"), "strtok_r": ("ssp", "s"), "strcasecmp": ("ss", "i"),
    "strncasecmp": ("ssz", "i"), "strndup": ("sz", "s"),
    "getcwd": ("sz", "s"), "realpath": ("ss", "s"), "remove": ("s", "i"), "fdopen": ("is", "p"),
}

BUILTIN_FUNCS = {
    "index": "strchr",
    "ldexpl": "m_ldexp",
    "ldexpf": "m_ldexp",
    "strtold": "strtod",
    "strtof": "strtod",
    "longjmp": "longjmp",
    "_longjmp": "longjmp",
    "siglongjmp": "longjmp",
    "rindex": "strrchr",
    "printf": "printf",
    "fprintf": "fprintf",
    "sprintf": "sprintf",
    "snprintf": "snprintf",
    "puts": "puts",
    "putchar": "putchar",
    "getchar": "getchar",
    "malloc": "malloc",
    "calloc": "calloc",
    "realloc": "realloc",
    "free": "free",
    "memcpy": "memcpy",
    "memmove": "memmove",
    "memset": "memset",
    "memcmp": "memcmp",
    "strlen": "strlen",
    "strcmp": "strcmp",
    "strncmp": "strncmp",
    "strcpy": "strcpy",
    "strncpy": "strncpy",
    "strcat": "strcat",
    "strchr": "strchr",
    "strstr": "strstr",
    "atoi": "atoi",
    "abs": "cabs",
    "labs": "clabs",
    "exit": "cexit",
    "abort": "cabort",
    "rand": "crand",
    "srand": "csrand",
    "qsort": "qsort",
    "fopen": "fopen",
    "fclose": "fclose",
    "fgetc": "fgetc",
    "fputc": "fputc",
    "getc": "fgetc",
    "putc": "fputc",
    "fread": "fread",
    "fwrite": "fwrite",
    "isdigit": "isdigit",
    "isspace": "isspace",
    "isalpha": "isalpha",
    "isalnum": "isalnum",
    "isupper": "isupper",
    "islower": "islower",
    "tolower": "tolower",
    "toupper": "toupper",
    "__cpyast_assert_fail": "assert_fail",
    "sqrt": "m_sqrt",
    "sin": "m_sin",
    "cos": "m_cos",
    "tan": "m_tan",
    "asin": "m_asin",
    "acos": "m_acos",
    "atan": "m_atan",
    "atan2": "m_atan2",
    "sinh": "m_sinh",
    "cosh": "m_cosh",
    "tanh": "m_tanh",
    "exp": "m_exp",
    "exp2": "m_exp2",
    "log": "m_log",
    "log10": "m_log10",
    "log2": "m_log2",
    "pow": "m_pow",
    "cbrt": "m_cbrt",
    "hypot": "m_hypot",
    "floor": "m_floor",
    "ceil": "m_ceil",
    "fabs": "m_fabs",
    "fmod": "m_fmod",
    "round": "m_round",
    "trunc": "m_trunc",
    "modf": "m_modf",
    "frexp": "m_frexp",
    "ldexp": "m_ldexp",
    "fmin": "m_fmin",
    **{_k: "lc_" + _k for _k in LIBC_SIG},
    "fmax": "m_fmax",
    "isnan": "m_isnan",
    "isinf": "m_isinf",
    "vprintf": "vprintf",
    "vfprintf": "vfprintf",
    "vsprintf": "vsprintf",
    "vsnprintf": "vsnprintf",
    "sscanf": "sscanf",
    "fgets": "fgets",
    "fputs": "fputs",
    "ungetc": "ungetc",
    "fflush": "fflush",
    "fseek": "fseek",
    "ftell": "ftell",
    "rewind": "rewind",
    "feof": "feof",
    "ferror": "ferror",
    "clearerr": "clearerr",
    "setvbuf": "setvbuf",
    "setbuf": "setbuf",
    "setlinebuf": "setlinebuf",
    "perror": "perror",
    "memchr": "memchr",
    "strrchr": "strrchr",
    "strcspn": "strcspn",
    "strspn": "strspn",
    "strpbrk": "strpbrk",
    "strncat": "strncat",
    "strdup": "strdup",
    "strerror": "strerror",
    "strtol": "strtol",
    "strtoul": "strtoul",
    "strtoll": "strtoll",
    "strtoull": "strtoull",
    "strtod": "strtod",
    "atol": "atol",
    "atoll": "atoll",
    "atof": "atof",
    "llabs": "cllabs",
    "bsearch": "bsearch",
    "getenv": "getenv",
    "isxdigit": "isxdigit",
    "ispunct": "ispunct",
    "isprint": "isprint",
    "isgraph": "isgraph",
    "iscntrl": "iscntrl",
    "isblank": "isblank",
    "__cpyast_errno_loc": "errno_loc",
    "__cpyast_va_start": "va_start",
    "__cpyast_va_end": "va_end",
    "__cpyast_va_copy": "va_copy",
    "__cpyast_va_arg": "va_arg",
}

BUILTIN_OBJS = {"stdin": "cstdin", "stdout": "stdout", "stderr": "stderr"}


def _unescape(body: str) -> bytes:
    out = bytearray()
    i = 0
    while i < len(body):
        if body[i] != "\\":
            out.append(ord(body[i]) & 255)
            i += 1
            continue
        i += 1
        if i >= len(body):
            break
        c = body[i]
        simple = {"n": 10, "r": 13, "t": 9, "0": 0, "\\": 92, "'": 39, '"': 34, "a": 7, "b": 8, "f": 12, "v": 11, "?": 63}
        if c in simple:
            out.append(simple[c])
            i += 1
            continue
        if c == "x":
            i += 1
            h = ""
            while i < len(body) and body[i] in "0123456789abcdefABCDEF":
                h += body[i]
                i += 1
            out.append(int(h or "0", 16) & 255)
            continue
        if c in "01234567":
            o = ""
            while i < len(body) and body[i] in "01234567" and len(o) < 3:
                o += body[i]
                i += 1
            out.append(int(o, 8) & 255)
            continue
        out.append(ord(c) & 255)
        i += 1
    return bytes(out)


def decode_string(tok: str) -> bytes:
    if tok.startswith("L"):
        tok = tok[1:]
    return _unescape(tok[1:-1])


def decode_char(tok: str) -> int:
    raw = _unescape(tok[1:-1])
    return raw[0] if raw else 0


def _walk_addr(node: c_ast.Node | None, acc: set[str]) -> None:
    if node is None:
        return
    if isinstance(node, c_ast.UnaryOp) and node.op == "&":
        e = node.expr
        if isinstance(e, c_ast.ID):
            acc.add(e.name)
    for _, ch in node.children():
        _walk_addr(ch, acc)


class Compiler:
    def __init__(self, mlong: int = 64, trap: bool = False, asan: bool = True, float_eval: str = "float", line_buffered: bool = False):
        self.mlong = 32 if mlong == 32 else 64
        self.trap = trap
        self.asan = asan
        self.float_eval = "double" if float_eval == "double" else "float"
        self.typedefs: dict[str, Ty] = {}
        self.tags: dict[tuple[str, str], Ty] = {}
        self._pack: int = 0
        self._pack_stack: list[tuple[str | None, int]] = []
        self.anon_i = 0
        self.global_scope = Scope()
        self.scope = self.global_scope
        self.func: str | None = None
        self.func_py: str = "<module>"
        self.func_ret: Ty | None = None
        # "py" — break/continue are Python's; ("inner", flag) — continue breaks
        # the inner one-shot loop so a for/do increment or test still runs.
        self.loops: list = []
        self.loop_i = 0
        self._sj_subst: dict[int, str] = {}   # setjmp(...) call node id -> Python name of its value
        self._sj_i = 0
        # simple_mode is set only while lowering a function whose every goto is
        # a forward edge to an enclosing block. It must stay false for every
        # other function: those paths have to match v7 byte for byte.
        self.simple_mode = False
        self.simple_g: str | None = None
        self.simple_loops: list = []
        self.simple_sw: list = []
        self._ctrl: dict | None = None
        self._label_ids: dict[str, int] = {}
        self._loop_label_names: dict[int, set[str]] = {}
        self._sw_label_names: dict[int, set[str]] = {}
        self.tmp_i = 0
        self.used_py: set[str] = {
            "_LMAP", "_rt", "_FTAB",
            "_rb", "_wb", "_rB", "_wB", "_rh", "_wh", "_rH", "_wH",
            "_ri", "_wi", "_rI", "_wI", "_rq", "_wq", "_rQ", "_wQ",
            "_rf", "_wf", "_rF", "_wF",
            "_H", "_ub", "_pb", "_uh", "_ph", "_uH", "_pH",
            "_ui", "_pi", "_uI", "_pI", "_uq", "_pq", "_uQ", "_pQ",
            "_uf", "_pf", "_uF", "_pF",
        }
        self.fn_hoist: dict[str, tuple[str, ast.expr]] = {}
        self.uses_ftab = False
        self.globals_assigned: set[str] = set()
        self.escapes: set[str] = set()
        self.funcs_ast: list[ast.stmt] = []
        self.inits: list[ast.stmt] = []
        self.main_py: str | None = None
        self.main_params = 0
        self.fn_names: list[str] = []
        self.static_fns: set[str] = set()
        self._emitted_globals: set[str] = set()
        self.file = "<input>"
        self.lmap: dict[tuple[str, int], tuple[str, int, str]] = {}
        self.fit_bits: dict[str, int] = {}
        self.range_bits: dict[str, int] = {}
        self.nonneg: set[str] = set()
        self.ptr_ge0: set[str] = set()
        self.cell_abs: dict[str, int | None] = {}
        self.arr_bad: set[str] = set()
        self.proven_abs: dict[str, int] = {}
        self.loop_entry: dict[str, int | None] = {}
        self.range_trips: list[int | None] = []
        self.implicit_warned: set[str] = set()
        # id(expr) → signed width that provably holds it. Memory loads are
        # already the cell width (a 'H' view is 0..65535), so promote() must
        # not mask them again.
        self.bounded: dict[int, int] = {}
        self.nonneg_expr: set[int] = set()
        self.uses_float = False
        self.f32_hoist: dict[tuple, str] = {}
        self.line_buffered = bool(line_buffered)
        self._str_pool: dict[bytes, str] = {}
        self._str_names: set[str] = set()
        self._fmt_pool: dict[bytes, tuple[str, tuple]] = {}
        self._init_types()
        self._seed_builtins()

    # -- types --------------------------------------------------------------

    def _init_types(self) -> None:
        def I(signed: bool, bits: int, rank: int, name: str) -> Ty:
            return Ty("int", bits=bits, signed=signed, rank=rank, name=name)

        self.VOID = Ty("void", name="void")
        self.BOOL = I(False, 1, 0, "_Bool")
        self.SCHAR = I(True, 8, 1, "signed char")
        self.UCHAR = I(False, 8, 1, "unsigned char")
        self.CHAR = I(True, 8, 1, "char")  # signed char, as on x86-64 gcc
        self.SHORT = I(True, 16, 2, "short")
        self.USHORT = I(False, 16, 2, "unsigned short")
        self.INT = I(True, 32, 3, "int")
        self.UINT = I(False, 32, 3, "unsigned int")
        lb = self.mlong
        self.LONG = I(True, lb, 4, "long")
        self.ULONG = I(False, lb, 4, "unsigned long")
        self.LLONG = I(True, 64, 5, "long long")
        self.ULLONG = I(False, 64, 5, "unsigned long long")
        self.SIZE = self.ULONG
        self.FLOAT = Ty("float", bits=32, name="float")
        self.DOUBLE = Ty("float", bits=64, name="double")

    def _seed_builtins(self) -> None:
        for name, meth in BUILTIN_OBJS.items():
            ty = self.pointer(Ty("opaque", name="FILE"))
            self.global_scope.table[name] = Sym(name, meth, ty, "builtin", builtin=meth, defined=True)

    def pointer(self, to: Ty) -> Ty:
        return Ty("ptr", pointee=to, name=to.pretty() + " *")

    def array(self, to: Ty, n: int | None, dim: object | None = None) -> Ty:
        return Ty("arr", pointee=to, length=n, dim=dim, name=to.pretty() + "[]")

    def fmt(self, ty: Ty) -> str:
        if ty.kind == "ptr":
            return "P"
        if ty.kind in ("void", "opaque"):
            return "B"
        if ty.kind == "arr":
            return self.fmt(ty.pointee)  # type: ignore[arg-type]
        if ty.kind == "float":
            return "f" if ty.bits <= 32 else "d"
        if ty.name == "_Bool":
            return "B"
        table = {
            (True, 8): "b",
            (False, 8): "B",
            (True, 16): "h",
            (False, 16): "H",
            (True, 32): "i",
            (False, 32): "I",
            (True, 64): "q",
            (False, 64): "Q",
            (False, 1): "B",
        }
        key = (ty.signed, ty.bits)
        if key not in table:
            self.err(f"no memory format for {ty.pretty()}")
        return table[key]

    def sizeof(self, ty: Ty) -> int:
        if ty.kind == "void":
            self.err("sizeof(void)")
        if ty.kind == "opaque":
            self.err(f"sizeof incomplete type {ty.pretty()}")
        if ty.kind == "ptr":
            return 8
        if ty.kind == "func":
            self.err("sizeof function")
        if ty.kind == "arr":
            if ty.length is None:
                self.err("sizeof incomplete array")
            return ty.length * self.sizeof(ty.pointee)  # type: ignore[arg-type]
        if ty.kind in ("struct", "union"):
            ty = self.resolve(ty)
            if not ty.fields and ty.size == 0 and ty.name:
                self.err(f"sizeof incomplete type {ty.pretty()}")
            return ty.size
        if ty.name == "_Bool":
            return 1
        return max(ty.bits // 8, 1)

    def resolve(self, ty: Ty | None) -> Ty:
        if ty is None:
            return self.VOID
        if ty.kind in ("struct", "union") and ty.name:
            found = self.tags.get((ty.kind, ty.name))
            if found is not None:
                ty = found
        # A pointer typed while the tag was still incomplete keeps the old
        # object. The tag table has the finished one; chase one level only.
        if ty.kind == "ptr" and ty.pointee is not None and ty.pointee.kind in ("struct", "union") and ty.pointee.name:
            p = self.tags.get((ty.pointee.kind, ty.pointee.name))
            if p is not None and p is not ty.pointee:
                return self.pointer(p)
        if ty.kind == "arr" and ty.pointee is not None and ty.pointee.kind in ("struct", "union") and ty.pointee.name:
            p = self.tags.get((ty.pointee.kind, ty.pointee.name))
            if p is not None and p is not ty.pointee:
                return self.array(p, ty.length, ty.dim)
        return ty

    def _handle_pragma(self, node: c_ast.Pragma) -> None:
        s = (node.string or "").strip()
        if s == "__cpyast_pack_reset":
            self._pack = 0
            self._pack_stack.clear()
            return
        m = re.match(r"^pack\s*\((.*)\)$", s)
        if not m:
            return
        inner = m.group(1).strip()
        if not inner:
            self._pack = 0
            return
        args = [a.strip() for a in inner.split(",") if a.strip()]
        valid = {0, 1, 2, 4, 8, 16}
        if len(args) == 1:
            a0 = args[0]
            if a0 == "push":
                self._pack_stack.append((None, self._pack))
            elif a0 == "pop":
                if self._pack_stack:
                    _, self._pack = self._pack_stack.pop()
                else:
                    self._pack = 0
            elif a0.isdigit() and int(a0) in valid:
                self._pack = int(a0)
            return
        act = args[0]
        if act == "push":
            if len(args) == 2:
                if args[1].isdigit():
                    n = int(args[1])
                    if n in valid:
                        self._pack_stack.append((None, self._pack))
                        self._pack = n
                else:
                    self._pack_stack.append((args[1], self._pack))
            elif len(args) >= 3 and args[2].isdigit():
                n = int(args[2])
                if n in valid:
                    self._pack_stack.append((args[1], self._pack))
                    self._pack = n
        elif act == "pop":
            if len(args) == 2:
                if args[1].isdigit():
                    n = int(args[1])
                    if self._pack_stack:
                        self._pack_stack.pop()
                    if n in valid:
                        self._pack = n
                else:
                    tag = args[1]
                    for idx in range(len(self._pack_stack) - 1, -1, -1):
                        if self._pack_stack[idx][0] == tag:
                            self._pack = self._pack_stack[idx][1]
                            del self._pack_stack[idx:]
                            break
            elif len(args) >= 3:
                tag = args[1]
                for idx in range(len(self._pack_stack) - 1, -1, -1):
                    if self._pack_stack[idx][0] == tag:
                        self._pack = self._pack_stack[idx][1]
                        del self._pack_stack[idx:]
                        break
                if args[2].isdigit() and int(args[2]) in valid:
                    self._pack = int(args[2])

    def _agg_type(self, kind: str, st: c_ast.Struct | c_ast.Union) -> Ty:
        name = getattr(st, "name", None)
        if not getattr(st, "decls", None):
            if name:
                found = self.tags.get((kind, name))
                if found is not None:
                    return found
                inc = Ty(kind, name=name, size=0, align=1)
                self.tags[(kind, name)] = inc
                return inc
            return Ty(kind, name="", size=0, align=1)
        tname = self._tag_name(kind, name)
        # Register incomplete first so `struct node { struct node *next; }` resolves.
        self.tags[(kind, tname)] = Ty(kind, name=tname, size=0, align=1)
        raw: list[tuple[str | None, Ty, int | None, int]] = []
        for d in st.decls:
            if isinstance(d, c_ast.Pragma):
                self._handle_pragma(d)
                continue
            if not isinstance(d, c_ast.Decl):
                self.err("unsupported aggregate member", d)
            bs_node = getattr(d, "bitsize", None)
            bs: int | None = None
            fty = self.type_of(d.type)
            if bs_node is not None:
                bs = self.const_eval(bs_node)
                rfty = self.resolve(fty)
                if not self._is_int(rfty):
                    self.err("bit-field has non-integer type", d)
                if bs < 0 or bs > rfty.bits:
                    self.err("invalid bit-field width", d)
                if bs == 0 and d.name:
                    self.err("zero width for named bit-field", d)
            elif not d.name:
                # C11 anonymous struct/union member: its fields are found through it (_field)
                if not self._is_agg(self.resolve(fty)):
                    self.err("unnamed aggregate member is not supported", d)
                self.anon_i += 1
                raw.append((f"__anon{self.anon_i}", fty, None, self._pack))
                continue
            raw.append((d.name, fty, bs, self._pack))
        size, align, fields = self._layout(kind, raw)
        done = Ty(kind, name=tname, fields=fields, size=size, align=align)
        self.tags[(kind, tname)] = done
        return done

    def _enum_type(self, en: c_ast.Enum) -> Ty:
        if en.values is None:
            return self.INT
        n = -1
        for e in en.values.enumerators:
            if e.value is not None:
                n = self.const_eval(e.value)
            else:
                n += 1
            self.scope.table[e.name] = Sym(e.name, e.name, self.INT, "enum", init=n)
        return self.INT

    def _is_int(self, ty: Ty) -> bool:
        return ty.kind == "int" or ty.name == "_Bool"

    def _is_agg(self, ty: Ty) -> bool:
        return ty.kind in ("struct", "union")

    def _is_zero(self, index: ast.expr | None) -> bool:
        return isinstance(index, ast.Constant) and index.value == 0

    def _view_fmt(self, ty: Ty | None) -> str:
        """Element format of a pointer to `ty`. Aggregates stay bytes."""
        if ty is None:
            return "B"
        ty = self.resolve(ty)
        if ty.kind in ("void", "opaque", "struct", "union"):
            return "B"
        if ty.kind in ("func", "ptr"):
            return "P"
        if ty.kind == "arr":
            kind, leaf = self.leaf_info(ty)
            if kind == "scalar":
                return self.fmt(leaf)
            if kind == "ptr":
                return "P"
            return "B"
        if self._is_int(ty) or ty.kind == "float":
            return self.fmt(ty)
        return "B"

    def _mulc(self, idx: ast.expr, k: int) -> ast.expr:
        if k == 1:
            return idx
        if isinstance(idx, ast.Constant) and isinstance(idx.value, int):
            return self.const(idx.value * k)
        return ast.BinOp(left=idx, op=ast.Mult(), right=self.const(k))

    _MEM_R = {
        "b": "_rb", "B": "_rB",
        "h": "_rh", "H": "_rH",
        "i": "_ri", "I": "_rI",
        "q": "_rq", "Q": "_rQ",
        "P": "_rQ",
        "f": "_rf", "d": "_rF",
    }
    _MEM_W = {
        "b": "_wb", "B": "_wB",
        "h": "_wh", "H": "_wH",
        "i": "_wi", "I": "_wI",
        "q": "_wq", "Q": "_wQ",
        "P": "_wQ",
        "f": "_wf", "d": "_wF",
    }

    def _mem_fmt(self, ty: Ty) -> str:
        ty = self.resolve(ty)
        if ty.kind in ("ptr", "func"):
            return "P"
        return self.fmt(ty)

    def _mem_es(self, ty: Ty) -> int:
        ty = self.resolve(ty)
        if ty.kind in ("ptr", "func"):
            return 8
        return self.sizeof(ty)

    _STRUCT_U = {
        "b": "_ub", "h": "_uh", "H": "_uH", "i": "_ui", "I": "_uI",
        "q": "_uq", "Q": "_uQ", "P": "_uQ", "f": "_uf", "d": "_uF",
    }
    _STRUCT_P = {
        "b": "_pb", "h": "_ph", "H": "_pH", "i": "_pi", "I": "_pI",
        "q": "_pq", "Q": "_pQ", "P": "_pQ", "f": "_pf", "d": "_pF",
    }

    def _mem_rd(self, addr: ast.expr, ty: Ty) -> ast.expr:
        fmt = self._mem_fmt(ty)
        if not self.asan:
            if fmt == "B":
                return ast.Subscript(value=self.nm("_H"), slice=addr, ctx=ast.Load())
            ufn = self._STRUCT_U[fmt]
            return ast.Subscript(
                value=ast.Call(func=self.nm(ufn), args=[self.nm("_H"), addr], keywords=[]),
                slice=self.const(0),
                ctx=ast.Load(),
            )
        fn = self._MEM_R[fmt]
        return ast.Call(func=self.nm(fn), args=[addr], keywords=[])

    def _mem_wr(self, addr: ast.expr, ty: Ty, value: ast.expr) -> ast.expr:
        fn = self._MEM_W[self._mem_fmt(ty)]
        return ast.Call(func=self.nm(fn), args=[addr, value], keywords=[])

    def _mem_wr_stmt(self, addr: ast.expr, ty: Ty, value: ast.expr) -> ast.stmt:
        fmt = self._mem_fmt(ty)
        if not self.asan:
            if fmt in ("B", "b"):
                if (
                    fmt == "b"
                    and isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Attribute)
                    and isinstance(value.func.value, ast.Name)
                    and value.func.value.id == "_rt"
                    and value.func.attr == "wrap_s"
                    and len(value.args) == 2
                    and isinstance(value.args[1], ast.Constant)
                    and value.args[1].value == 8
                ):
                    value = value.args[0]
                return ast.Assign(
                    targets=[ast.Subscript(value=self.nm("_H"), slice=addr, ctx=ast.Store())],
                    value=self.mask_n(value, 8),
                )
            pfn = self._STRUCT_P[fmt]
            return ast.Expr(value=ast.Call(func=self.nm(pfn), args=[self.nm("_H"), addr, value], keywords=[]))
        return ast.Expr(value=self._mem_wr(addr, ty, value))

    def _fn_ref(self, sym: Sym) -> ast.expr:
        self.uses_ftab = True
        if sym.kind == "builtin" and (sym.builtin in BUILTIN_FUNCS.values() or sym.name in BUILTIN_FUNCS):
            meth = BUILTIN_FUNCS.get(sym.name) or sym.builtin
            assert meth
            key = f"__rt_{meth}"
            target: ast.expr = ast.Attribute(value=self.nm("_rt"), attr=meth, ctx=ast.Load())
        else:
            key = sym.py
            target = self.nm(sym.py)
        hit = self.fn_hoist.get(key)
        if hit is not None:
            return self.nm(hit[0])
        hname = f"_FN_{key}"
        while hname in self.used_py:
            hname = f"_FN_{key}_{len(self.used_py)}"
        self.used_py.add(hname)
        self.fn_hoist[key] = (hname, target)
        return self.nm(hname)

    def _padd_bytes(self, base: ast.expr, nbytes: ast.expr) -> ast.expr:
        if self._is_zero(nbytes):
            return base
        if isinstance(nbytes, ast.Constant) and isinstance(nbytes.value, int):
            if isinstance(base, ast.BinOp) and isinstance(base.op, ast.Add):
                if isinstance(base.right, ast.Constant) and isinstance(base.right.value, int):
                    total = base.right.value + nbytes.value
                    if total == 0:
                        return base.left
                    return ast.BinOp(left=base.left, op=ast.Add(), right=self.const(total))
        return ast.BinOp(left=base, op=ast.Add(), right=nbytes)

    def _field(self, ty: Ty, fname: str, node: object) -> tuple[Ty, int, tuple[int, int] | None]:
        ty = self.resolve(ty)
        if ty.kind not in ("struct", "union"):
            self.err(f"member '{fname}' of non-aggregate", node)
        for f in ty.fields:
            if f[0] == fname:
                return self.resolve(f[1]), f[2], (f[3] if len(f) > 3 else None)
        hit = self._anon_field(ty, fname)
        if hit is not None:
            return hit
        self.err(f"no member named '{fname}'", node)
        raise AssertionError

    def _anon_field(self, ty: Ty, fname: str) -> tuple[Ty, int, tuple[int, int] | None] | None:
        for f in ty.fields:
            if isinstance(f[0], str) and f[0].startswith("__anon"):
                sub = self.resolve(f[1])
                for g in sub.fields:
                    if g[0] == fname:
                        return self.resolve(g[1]), f[2] + g[2], (g[3] if len(g) > 3 else None)
                deep = self._anon_field(sub, fname)
                if deep is not None:
                    return deep[0], f[2] + deep[1], deep[2]
        return None

    def _member_lv(self, base: ast.expr, fty: Ty, off: int, bf: tuple[int, int] | None = None) -> LV:
        fty = self.resolve(fty)
        if bf is not None:
            return LV("bf", fty, base=base, index=self.const(off), bf=bf)
        if fty.kind == "arr" or self._is_agg(fty):
            addr = self._padd_bytes(base, self.const(off))
            return LV("addr", fty, base=addr, index=self.const(0))
        if fty.kind in ("ptr", "func"):
            pty = fty if fty.kind == "ptr" else self.pointer(fty)
            return LV("pref", pty, base=base, index=self.const(off))
        return LV("byte", fty, base=base, index=self.const(off))

    def _lv_addr(self, lv: LV) -> ast.expr:
        """Address of the object the lvalue denotes."""
        if lv.kind == "bf":
            self.err("cannot take address of bit-field")
        if lv.kind == "name":
            assert lv.py is not None
            return self.nm(lv.py)
        if lv.kind == "func":
            assert lv.base is not None
            return lv.base
        assert lv.base is not None
        if lv.kind == "addr":
            if self._is_zero(lv.index):
                return lv.base
            assert lv.index is not None
            return self._padd_bytes(lv.base, lv.index)
        assert lv.index is not None
        if lv.kind in ("byte", "pref"):
            return self._padd_bytes(lv.base, lv.index)
        es = self._mem_es(lv.ty)
        return self._padd_bytes(lv.base, self._mulc(lv.index, es))

    def _index_lv(self, base: ast.expr, bty: Ty, idx: ast.expr, node: object) -> LV:
        if bty.kind == "arr":
            bty = self.pointer(bty.pointee)  # type: ignore[arg-type]
        if bty.kind != "ptr" or bty.pointee is None:
            self.err("not indexable", node)
        elem = self.resolve(bty.pointee)
        if elem.kind in ("void", "opaque"):
            self.err("cannot index incomplete type", node)
        if self._is_int(elem) or elem.kind == "float" or elem.kind in ("ptr", "func"):
            et = elem if elem.kind != "func" else self.pointer(elem)
            return LV("mem", et, base=base, index=idx)
        es = self.sizeof(elem)
        return LV("addr", elem, base=self._padd_bytes(base, self._mulc(idx, es)), index=self.const(0))

    def _struct_loc(self, node: c_ast.Node) -> LV:
        if isinstance(node, c_ast.ID):
            sym = self.lookup(node.name, node)
            ty = self.resolve(sym.ty)
            if not self._is_agg(ty):
                self.err("member reference base is not a structure or union", node)
            return LV("addr", ty, py=sym.py, sym=sym, base=self.nm(sym.py), index=self.const(0))
        if isinstance(node, (c_ast.ArrayRef, c_ast.StructRef, c_ast.UnaryOp)):
            lv = self.as_lvalue(node)
            ty = self.resolve(lv.ty)
            if self._is_agg(ty):
                if lv.kind == "addr":
                    return lv
                return LV("addr", ty, base=self._lv_addr(lv), index=self.const(0))
        e, t = self.gen_expr(node)
        t = self.resolve(t)
        if self._is_agg(t):
            return LV("addr", t, base=e, index=self.const(0))
        self.err("member reference base is not a structure or union", node)
        raise AssertionError

    def _byte_load(self, base: ast.expr, off: ast.expr, ty: Ty) -> ast.expr:
        return self._mem_rd(self._padd_bytes(base, off), ty)

    def _byte_store_stmts(self, base: ast.expr, off: ast.expr, ty: Ty, value: ast.expr) -> list[ast.stmt]:
        return [self._mem_wr_stmt(self._padd_bytes(base, off), ty, value)]

    def _byte_store_expr(self, base: ast.expr, off: ast.expr, ty: Ty, value: ast.expr) -> ast.expr:
        return self._mem_wr(self._padd_bytes(base, off), ty, value)

    def _storage(self, ty: Ty) -> tuple[str, int, str]:
        """('flat'|'bytes', count, fmt) for an array or aggregate object."""
        ty = self.resolve(ty)
        if self._is_agg(ty):
            return "bytes", self.sizeof(ty), "B"
        if ty.kind != "arr":
            self.err(f"not an object type {ty.pretty()}")
        kind, leaf = self.leaf_info(ty)
        if kind == "scalar":
            return "flat", self.elem_leaves(ty), self.fmt(leaf)
        if kind == "ptr":
            return "flat", self.elem_leaves(ty), "P"
        return "bytes", self.sizeof(ty), "B"

    def _finish_array(self, ty: Ty, init: c_ast.Node | None) -> Ty:
        if ty.kind != "arr" or ty.length is not None or init is None:
            return ty
        n = self._infer_len(init)
        if n is None:
            return ty
        return self.array(ty.pointee, n, None)  # type: ignore[arg-type]

    def _infer_len(self, init: c_ast.Node) -> int | None:
        if isinstance(init, c_ast.Constant) and init.type == "string":
            return len(decode_string(init.value)) + 1
        if not isinstance(init, c_ast.InitList):
            return None
        n = 0
        i = 0
        for item in init.exprs:
            if isinstance(item, c_ast.NamedInitializer):
                i = self._design_index(item.name)
            n = max(n, i + 1)
            i += 1
        return n

    def _design_index(self, names: list) -> int:
        d = names[0]
        if isinstance(d, c_ast.Constant) and d.type not in ("string", "char"):
            return self.const_eval(d)
        # pycparser 3.12: ArrayDesignator(expr=Constant). 2.21/3.11 pass a bare Constant.
        expr = getattr(d, "expr", None)
        if expr is not None and not isinstance(d, c_ast.Constant):
            return self.const_eval(expr)
        return self.const_eval(d)

    def _intern_str(self, blob: bytes) -> ast.Name:
        if not blob.endswith(b"\x00"):
            blob = blob + b"\x00"
        name = self._str_pool.get(blob)
        if name is None:
            idx = len(self._str_pool)
            name = f"_S{idx}"
            while name in self.used_py:
                idx += 1
                name = f"_S{idx}"
            self.used_py.add(name)
            self._str_pool[blob] = name
            self._str_names.add(name)
        return self.nm(name)

    def _intern_fmt(self, raw: bytes) -> tuple[str | None, bytes | None]:
        """Return (None, lit_bytes) if format has no % specs, else (global_name, None)."""
        parsed = _parse_fmt(raw)
        if not parsed:
            return None, b""
        if len(parsed) == 1 and isinstance(parsed[0], bytes):
            return None, parsed[0]
        entry = self._fmt_pool.get(raw)
        if entry is None:
            idx = len(self._fmt_pool)
            name = f"_F{idx}"
            while name in self.used_py:
                idx += 1
                name = f"_F{idx}"
            self.used_py.add(name)
            self._fmt_pool[raw] = (name, parsed)
        else:
            name = entry[0]
        return name, None

    def _ast_parsed_fmt(self, parsed: tuple) -> ast.Tuple:
        elts: list[ast.expr] = []
        for item in parsed:
            if isinstance(item, bytes):
                elts.append(self.const(item))
            else:
                elts.append(ast.Tuple(elts=[self.const(x) for x in item], ctx=ast.Load()))
        return ast.Tuple(elts=elts, ctx=ast.Load())

    def _init_string(self, addr: ast.expr, ty: Ty, init: c_ast.Constant) -> list[ast.stmt]:
        data = decode_string(init.value) + b"\x00"
        n = len(data)
        if ty.kind == "arr" and ty.length is not None:
            n = min(n, self.sizeof(ty))
        blob = data[:n]
        src = self._intern_str(blob)
        return [ast.Expr(value=self.rt("memcpy", [addr, src, self.const(n)]))]

    def _sub_addr(self, addr: ast.expr, elem: Ty, i: int, scalar_view: bool) -> tuple[ast.expr, bool]:
        elem = self.resolve(elem)
        return self._padd_bytes(addr, self.const(i * self.sizeof(elem))), False

    def _init_into(self, addr: ast.expr, ty: Ty, init: c_ast.Node, scalar_view: bool, node: object) -> list[ast.stmt]:
        ty = self.resolve(ty)
        if isinstance(init, c_ast.InitList):
            if ty.kind == "arr":
                return self._init_arr(addr, ty, init, scalar_view, node)
            if self._is_agg(ty):
                return self._init_fields(addr, ty, init, node)
            self.err("aggregate initializer for a scalar", node)
        if ty.kind == "arr" and isinstance(init, c_ast.Constant) and init.type == "string":
            return self._init_string(addr, ty, init)
        if self._is_agg(ty):
            e, t = self.gen_expr(init)
            if not self._is_agg(t):
                self.err("structure initializer is not a structure", node)
            return [ast.Expr(value=self.rt("memcpy", [addr, e, self.const(self.sizeof(ty))]))]
        self.err("unsupported initializer", node)
        return []

    def _init_arr(self, addr: ast.expr, ty: Ty, init: c_ast.InitList, scalar_view: bool, node: object) -> list[ast.stmt]:
        pos = [0]
        return self._fill_arr(addr, ty, list(init.exprs), pos, scalar_view, node, elided=False)

    def _wants_elision(self, elem: Ty, item: c_ast.Node) -> bool:
        """Scalar where a brace was omitted: the subaggregate takes the next values."""
        elem = self.resolve(elem)
        expr = item.expr if isinstance(item, c_ast.NamedInitializer) else item
        if isinstance(expr, c_ast.InitList):
            return False
        if isinstance(expr, c_ast.Constant) and expr.type == "string":
            return False
        return elem.kind == "arr" or self._is_agg(elem)

    def _stop_elision(self, elem: Ty, item: c_ast.Node) -> bool:
        """A brace or designator that closes this unbraced subobject."""
        if isinstance(item, c_ast.NamedInitializer):
            return True
        elem = self.resolve(elem)
        if isinstance(item, c_ast.InitList) and not (elem.kind == "arr" or self._is_agg(elem)):
            return True
        return False

    def _fill_arr(
        self,
        addr: ast.expr,
        ty: Ty,
        exprs: list,
        pos: list,
        scalar_view: bool,
        node: object,
        elided: bool,
    ) -> list[ast.stmt]:
        elem = self.resolve(ty.pointee)  # type: ignore[arg-type]
        length = ty.length if ty.length is not None else 10**9
        stmts: list[ast.stmt] = []
        i = 0
        while i < length and pos[0] < len(exprs):
            item = exprs[pos[0]]
            if isinstance(item, c_ast.NamedInitializer):
                if elided:
                    break
                i = self._design_index(item.name)
                pos[0] += 1
                stmts.extend(self._init_elem(addr, elem, i, item.expr, scalar_view, node))
                i += 1
                continue
            if elided and self._stop_elision(elem, item):
                break
            if self._wants_elision(elem, item):
                before = pos[0]
                sub, sub_sc = self._sub_addr(addr, elem, i, scalar_view)
                stmts.extend(self._elide_into(sub, elem, exprs, pos, sub_sc, node))
                if pos[0] == before:
                    break
                i += 1
                continue
            pos[0] += 1
            stmts.extend(self._init_elem(addr, elem, i, item, scalar_view, node))
            i += 1
        return stmts

    def _elide_into(
        self, addr: ast.expr, ty: Ty, exprs: list, pos: list, scalar_view: bool, node: object
    ) -> list[ast.stmt]:
        ty = self.resolve(ty)
        if ty.kind == "arr":
            return self._fill_arr(addr, ty, exprs, pos, scalar_view, node, elided=True)
        if self._is_agg(ty):
            return self._elide_fields(addr, ty, exprs, pos, node)
        return []

    def _elide_fields(self, addr: ast.expr, ty: Ty, exprs: list, pos: list, node: object) -> list[ast.stmt]:
        fields = list(self.resolve(ty).fields)
        stmts: list[ast.stmt] = []
        fi = 0
        while fi < len(fields) and pos[0] < len(exprs):
            item = exprs[pos[0]]
            if isinstance(item, c_ast.NamedInitializer):
                break
            finfo = fields[fi]
            _nm, fty, off = finfo[0], finfo[1], finfo[2]
            bf = finfo[3] if len(finfo) > 3 else None
            fty = self.resolve(fty)
            if bf is None and self._stop_elision(fty, item):
                break
            if bf is None and self._wants_elision(fty, item):
                before = pos[0]
                sub, scalar = self._field_view(addr, fty, off)
                stmts.extend(self._elide_into(sub, fty, exprs, pos, scalar, node))
                if pos[0] == before:
                    break
                fi += 1
                continue
            pos[0] += 1
            stmts.extend(self._init_field_one(addr, fty, off, item, node, bf))
            fi += 1
        return stmts

    def _field_view(self, addr: ast.expr, fty: Ty, off: int) -> tuple[ast.expr, bool]:
        return self._padd_bytes(addr, self.const(off)), False

    def _init_field_one(self, addr: ast.expr, fty: Ty, off: int, expr: c_ast.Node, node: object, bf: tuple[int, int] | None = None) -> list[ast.stmt]:
        fty = self.resolve(fty)
        if bf is not None:
            e, t = self.gen_expr(expr)
            val = self.convert(e, t, fty, False, expr)
            bit_off, width = bf
            signed = 1 if (fty.signed and fty.name != "_Bool") else 0
            return [ast.Expr(value=self.rt("bf_wr", [addr, self.const(off), self.const(bit_off), self.const(width), self.const(signed), val]))]
        if isinstance(expr, c_ast.InitList) or (
            fty.kind == "arr" and isinstance(expr, c_ast.Constant) and expr.type == "string"
        ):
            sub, scalar = self._field_view(addr, fty, off)
            return self._init_into(sub, fty, expr, scalar, expr)
        if self._is_agg(fty):
            e, t = self.gen_expr(expr)
            sub = self._padd_bytes(addr, self.const(off))
            return [ast.Expr(value=self.rt("memcpy", [sub, e, self.const(self.sizeof(fty))]))]
        if fty.kind == "arr":
            self.err("array member needs a brace or string initializer", expr)
        e, t = self.gen_expr(expr)
        dst = fty if fty.kind != "func" else self.pointer(fty)
        val = self.convert(e, t, dst, False, expr)
        if self._is_int(fty):
            val = self.finish_store(fty, val)
        return self._byte_store_stmts(addr, self.const(off), dst, val)

    def _init_elem(
        self, addr: ast.expr, elem: Ty, i: int, expr: c_ast.Node, scalar_view: bool, node: object
    ) -> list[ast.stmt]:
        elem = self.resolve(elem)
        if isinstance(expr, c_ast.InitList) or (
            elem.kind == "arr" and isinstance(expr, c_ast.Constant) and expr.type == "string"
        ):
            sub, sub_sc = self._sub_addr(addr, elem, i, scalar_view)
            return self._init_into(sub, elem, expr, sub_sc, expr)
        if self._is_agg(elem):
            sub, _ = self._sub_addr(addr, elem, i, scalar_view)
            e, t = self.gen_expr(expr)
            if not self._is_agg(t):
                self.err("structure initializer is not a structure", expr)
            return [ast.Expr(value=self.rt("memcpy", [sub, e, self.const(self.sizeof(elem))]))]
        e, t = self.gen_expr(expr)
        dst = elem if elem.kind != "func" else self.pointer(elem)
        val = self.convert(e, t, dst, False, expr)
        if self._is_int(elem) or elem.kind == "float":
            if self._is_int(elem):
                val = self.finish_store(elem, val)
            return self._byte_store_stmts(addr, self.const(i * self.sizeof(elem)), elem, val)
        if elem.kind in ("ptr", "func"):
            return self._byte_store_stmts(addr, self.const(i * 8), dst, val)
        self.err("bad array initializer", expr)
        return []

    def _init_fields(self, addr: ast.expr, ty: Ty, init: c_ast.InitList, node: object) -> list[ast.stmt]:
        fields = list(self.resolve(ty).fields)
        stmts: list[ast.stmt] = []
        fi = 0
        for item in init.exprs:
            expr: c_ast.Node = item
            if isinstance(item, c_ast.NamedInitializer):
                d0 = item.name[0]
                fname = d0.name if isinstance(d0, c_ast.ID) else None
                if not fname:
                    self.err("unsupported field designator", item)
                fi = next((k for k, f in enumerate(fields) if f[0] == fname), -1)
                if fi < 0:
                    self.err(f"no member named '{fname}'", item)
                expr = item.expr
            if fi >= len(fields):
                self.err("too many initializers", item)
            finfo = fields[fi]
            _nm, fty, off = finfo[0], finfo[1], finfo[2]
            bf = finfo[3] if len(finfo) > 3 else None
            fty = self.resolve(fty)
            stmts.extend(self._init_field_one(addr, fty, off, expr, node, bf))
            fi += 1
        return stmts

    def _as_func(self, ty: Ty, node: object) -> Ty:
        ty = self.resolve(ty)
        if ty.kind == "ptr" and ty.pointee is not None:
            ty = self.resolve(ty.pointee)
        if ty.kind != "func" or ty.ret is None or ty.params is None:
            self.err("not a function or function pointer", node)
        return ty


    def align_of(self, ty: Ty) -> int:
        ty = self.resolve(ty)
        if ty.kind in ("struct", "union"):
            return max(ty.align, 1)
        if ty.kind == "arr":
            return self.align_of(ty.pointee)  # type: ignore[arg-type]
        if ty.kind == "ptr" or ty.kind == "func":
            return 8
        if ty.name == "_Bool" or ty.bits <= 8:
            return 1
        if ty.bits <= 16:
            return 2
        if ty.bits <= 32:
            return 4
        return 8

    def leaf_info(self, ty: Ty) -> tuple[str, Ty]:
        """('scalar'|'ptr'|'agg', leaf type) of an array's ultimate element."""
        ty = self.resolve(ty)
        if ty.kind == "arr":
            return self.leaf_info(ty.pointee)  # type: ignore[arg-type]
        if ty.kind == "ptr" or ty.kind == "func":
            return "ptr", ty
        if ty.kind == "int" or ty.name == "_Bool" or ty.kind == "float":
            return "scalar", ty
        return "agg", ty

    def elem_leaves(self, ty: Ty) -> int:
        ty = self.resolve(ty)
        if ty.kind == "arr":
            if ty.length is None:
                self.err("array length is not known")
            return ty.length * self.elem_leaves(ty.pointee)  # type: ignore[arg-type]
        return 1

    def _tag_name(self, kind: str, name: str | None) -> str:
        if name:
            return name
        self.anon_i += 1
        return f"__anon{self.anon_i}"

    def _layout(self, kind: str, fields: list[tuple[str | None, Ty, int | None, int]]) -> tuple[int, int, tuple]:
        align = 1
        out: list[tuple] = []
        if kind == "union":
            size = 0
            for name, ty, bs, fpack in fields:
                ty = self.resolve(ty)
                a = self.align_of(ty)
                if fpack > 0:
                    a = min(a, fpack)
                if bs is not None:
                    if bs == 0:
                        continue
                    if name:
                        align = max(align, a)
                        size = max(size, self.sizeof(ty))
                        out.append((name, ty, 0, (0, bs)))
                    else:
                        size = max(size, (bs + 7) // 8)
                else:
                    align = max(align, a)
                    size = max(size, self.sizeof(ty))
                    out.append((name, ty, 0, None))
            if align:
                size = (size + align - 1) // align * align
            return size, align, tuple(out)
        bit_pos = 0
        for name, ty, bs, fpack in fields:
            ty = self.resolve(ty)
            a = self.align_of(ty)
            if fpack > 0:
                a = min(a, fpack)
            if bs is not None:
                tsz = self.sizeof(ty)
                unit_bits = tsz * 8
                if bs == 0:
                    ub = a * 8 if (fpack > 0 and fpack < tsz) else unit_bits
                    if bit_pos % ub != 0:
                        bit_pos = (bit_pos + ub - 1) // ub * ub
                    continue
                if name:
                    align = max(align, a)
                if fpack == 0 or fpack >= tsz:
                    rem = bit_pos % unit_bits
                    if rem != 0 and rem + bs > unit_bits:
                        bit_pos = (bit_pos + unit_bits - 1) // unit_bits * unit_bits
                byte_off = bit_pos // 8
                bit_in_byte = bit_pos % 8
                if name:
                    out.append((name, ty, byte_off, (bit_in_byte, bs)))
                bit_pos += bs
            else:
                off = (bit_pos + 7) // 8
                align = max(align, a)
                off = (off + a - 1) // a * a
                out.append((name, ty, off, None))
                bit_pos = (off + self.sizeof(ty)) * 8
        size = (bit_pos + 7) // 8
        if align:
            size = (size + align - 1) // align * align
        return size, align, tuple(out)

    # -- diagnostics / ast helpers ------------------------------------------

    def err(self, msg: str, node: object | None = None) -> None:
        file, line, col = self.file, 1, 1
        coord = getattr(node, "coord", None) if node is not None else None
        if coord is not None:
            file = getattr(coord, "file", None) or file
            line = getattr(coord, "line", None) or line
            col = getattr(coord, "column", None) or col
        raise CError(f"{file}:{line}:{col}: error: {msg}")

    def nm(self, name: str, ctx: ast.expr_context | None = None) -> ast.Name:
        return ast.Name(id=name, ctx=ctx or ast.Load())

    def const(self, v: object) -> ast.Constant:
        return ast.Constant(value=v)

    def rt(self, method: str, args: list[ast.expr]) -> ast.Call:
        return ast.Call(
            func=ast.Attribute(value=self.nm("_rt"), attr=method, ctx=ast.Load()),
            args=args,
            keywords=[],
        )

    def rt_attr(self, name: str) -> ast.Attribute:
        return ast.Attribute(value=self.nm("_rt"), attr=name, ctx=ast.Load())

    def walrus(self, name: str, value: ast.expr) -> ast.NamedExpr:
        return ast.NamedExpr(target=self.nm(name, ast.Store()), value=value)

    def seq(self, parts: list[ast.expr]) -> ast.expr:
        parts = [p for p in parts if p is not None]
        if len(parts) == 1:
            return parts[0]
        return ast.Subscript(
            value=ast.Tuple(elts=parts, ctx=ast.Load()),
            slice=self.const(-1),
            ctx=ast.Load(),
        )

    def tmp(self) -> str:
        self.tmp_i += 1
        name = f"_t{self.tmp_i}"
        self.used_py.add(name)
        return name

    def fresh(self, name: str, prefix: str = "v_") -> str:
        base = prefix + name
        if base not in self.used_py:
            self.used_py.add(base)
            return base
        n = 2
        while f"{base}_{n}" in self.used_py:
            n += 1
        py = f"{base}_{n}"
        self.used_py.add(py)
        return py

    def push(self) -> None:
        self.scope = Scope(self.scope)

    def pop(self) -> None:
        assert self.scope.parent is not None
        self.scope = self.scope.parent

    def lookup(self, name: str, node: object | None = None) -> Sym:
        sym = self.scope.lookup(name)
        if sym is None and name in BUILTIN_FUNCS:
            return self._implicit_builtin(name, node)
        if sym is None:
            self.err(f"'{name}' undeclared", node)
        return sym  # type: ignore[return-value]

    def _implicit_builtin(self, name: str, node: object | None) -> Sym:
        existing = self.global_scope.table.get(name)
        if existing is not None:
            return existing
        if name not in self.implicit_warned:
            self.implicit_warned.add(name)
            file, line, col = self.file, 1, 1
            coord = getattr(node, "coord", None) if node is not None else None
            if coord is not None:
                file = getattr(coord, "file", None) or file
                line = getattr(coord, "line", None) or line
                col = getattr(coord, "column", None) or col
            sys.stderr.write(
                f"{file}:{line}:{col}: warning: implicit declaration of function '{name}'\n"
            )
        ty = Ty("func", ret=self.INT, params=(), variadic=True, name="function")
        sym = Sym(name, "f_" + name, ty, "builtin", builtin=BUILTIN_FUNCS[name], defined=True)
        self.used_py.add(sym.py)
        self.global_scope.table[name] = sym
        return sym

    def mark(self, node: object) -> list[ast.stmt]:
        # Line map, not a call. otcc_py keeps the hot path free of _at()
        # and recovers file:line from the traceback when something fails.
        return []

    def apply_line(self, node: object, stmts: list[ast.stmt]) -> list[ast.stmt]:
        coord = getattr(node, "coord", None)
        if coord is None or not getattr(coord, "line", None):
            return stmts
        file = getattr(coord, "file", None) or self.file
        line = int(coord.line)
        func = self.func or "<module>"
        py = self.func_py or "<module>"
        self.lmap[(py, line)] = (file, line, func)
        for s in stmts:
            if getattr(s, "lineno", None):
                continue
            s.lineno = line
            s.col_offset = 0
            s.end_lineno = line
            s.end_col_offset = 1
        return stmts

    def cline(self, node: object) -> ast.expr:
        coord = getattr(node, "coord", None)
        line = int(getattr(coord, "line", 0) or 0) if coord is not None else 0
        return self.const(line)

    def _const_int(self, expr: ast.expr) -> int | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            return expr.value
        return None

    def mask_n(self, expr: ast.expr, bits: int) -> ast.expr:
        """Reduce expr modulo 2**bits. Unsigned debt is allowed until here."""
        v = self._const_int(expr)
        if v is not None:
            return self.const(v & ((1 << bits) - 1))
        limit = (1 << bits) - 1
        expr = self._peel_wide_mask(expr, limit)
        have = self._mask_const(expr)
        if have is not None and have <= limit:
            return expr
        if self._expr_nonneg(expr):
            vb = self.value_bits(expr)
            # Non-negative and within signed (bits+1) means 0 .. 2^bits-1.
            if vb is not None and vb <= bits + 1:
                return expr
        return ast.BinOp(left=expr, op=ast.BitAnd(), right=self.const(limit))

    def _mask_const(self, expr: ast.expr) -> int | None:
        if not isinstance(expr, ast.BinOp) or not isinstance(expr.op, ast.BitAnd):
            return None
        for side in (expr.left, expr.right):
            c = self._const_int(side)
            if c is not None and c >= 0:
                return c
        return None

    def _peel_wide_mask(self, expr: ast.expr, limit: int) -> ast.expr:
        have = self._mask_const(expr)
        if have is None or have <= limit or not isinstance(expr, ast.BinOp):
            return expr
        # K & e  equals  e  in the low bits of `limit` only when K has all of
        # those bits set. 0xFFFF0001 covers a 32-bit mask and not a 16-bit one.
        if (have & limit) != limit:
            return expr
        if self._const_int(expr.right) == have:
            return expr.left
        if self._const_int(expr.left) == have:
            return expr.right
        return expr

    def _signed_bits(self, v: int) -> int:
        if v >= 0:
            return v.bit_length() + 1
        return (v + 1).bit_length() + 1

    def value_bits(self, expr: ast.expr) -> int | None:
        """Signed width that provably holds expr, or None."""
        hit = self.bounded.get(id(expr))
        if hit is not None:
            return hit
        if isinstance(expr, ast.NamedExpr):
            return self.value_bits(expr.value)
        if isinstance(expr, ast.IfExp):
            a = self.value_bits(expr.body)
            b = self.value_bits(expr.orelse)
            if a is None or b is None:
                return None
            return max(a, b)
        v = self._const_int(expr)
        if v is not None:
            return self._signed_bits(v)
        if isinstance(expr, ast.Name):
            cap = self.proven_abs.get(expr.id)
            if cap is not None:
                return self._signed_bits(cap)
            return self.range_bits.get(expr.id)
        if isinstance(expr, ast.Compare) or (
            isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not)
        ):
            return 1
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitAnd):
            c = self._mask_const(expr)
            if c is not None:
                return self._signed_bits(c)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):
            c = self._const_int(expr.right)
            if c is not None and c > 0:
                return self._signed_bits(c - 1)
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.USub):
            if self._expr_nonneg(expr.operand):
                return self.value_bits(expr.operand)
            vb = self.value_bits(expr.operand)
            if vb is not None and vb <= 120:
                return vb + 1
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Sub)):
            a = self.value_bits(expr.left)
            b = self.value_bits(expr.right)
            if a is None or b is None or max(a, b) > 120:
                return None
            return max(a, b) + 1
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.UAdd):
            return self.value_bits(expr.operand)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            attr = expr.func.attr
            if attr in ("wrap_s", "to_s", "narrow_s", "fit_s") and len(expr.args) >= 2:
                b = self._const_int(expr.args[1])
                if b is not None:
                    return b
            if attr == "rd":
                return None
        return None

    def _expr_nonneg(self, expr: ast.expr) -> bool:
        if id(expr) in self.nonneg_expr:
            return True
        if isinstance(expr, ast.NamedExpr):
            return self._expr_nonneg(expr.value)
        if isinstance(expr, ast.IfExp):
            return self._expr_nonneg(expr.body) and self._expr_nonneg(expr.orelse)
        v = self._const_int(expr)
        if v is not None:
            return v >= 0
        if isinstance(expr, ast.Name):
            return expr.id in self.nonneg
        if isinstance(expr, ast.Attribute) and expr.attr == "base_i":
            return True
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return self._expr_nonneg(expr.left) and self._expr_nonneg(expr.right)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitAnd):
            c = self._mask_const(expr)
            return c is not None
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.LShift):
            return self._expr_nonneg(expr.left)
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.UAdd):
            return self._expr_nonneg(expr.operand)
        return False

    def note_stored(self, py: str, ty: Ty, value: ast.expr) -> None:
        self.proven_abs.pop(py, None)
        if ty.kind in ("ptr", "arr"):
            self._note_ptr(py, value)
            return
        if ty.kind != "int":
            self.nonneg.discard(py)
            self.range_bits.pop(py, None)
            self.fit_bits.pop(py, None)
            return
        vb = self.value_bits(value)
        if not ty.signed:
            self.nonneg.add(py)
            wide = ty.bits + 1
            self.range_bits[py] = wide if vb is None or vb > wide else vb
            return
        self.fit_bits[py] = ty.bits
        self.range_bits[py] = ty.bits if vb is None or vb > ty.bits else vb
        if self._expr_nonneg(value):
            self.nonneg.add(py)
        else:
            self.nonneg.discard(py)

    def _note_ptr(self, py: str, value: ast.expr) -> None:
        if self._base_ge0(value):
            self.ptr_ge0.add(py)
        else:
            self.ptr_ge0.discard(py)

    def _base_ge0(self, expr: ast.expr) -> bool:
        """True when this pointer value's base_i is proven >= 0.

        One-past-the-end still counts: the element index is >= 0, and a
        dereference past the end is an IndexError. A walk before the block
        (padd by a negative count) is not proven.
        """
        if isinstance(expr, ast.NamedExpr):
            return self._base_ge0(expr.value)
        if isinstance(expr, ast.Name):
            return expr.id in self.ptr_ge0 or expr.id in self._str_names
        if (
            isinstance(expr, ast.Subscript)
            and isinstance(expr.value, ast.Tuple)
            and expr.value.elts
            and isinstance(expr.slice, ast.Constant)
            and expr.slice.value == -1
        ):
            return self._base_ge0(expr.value.elts[-1])
        if not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute):
            return False
        attr = expr.func.attr
        if attr in ("arr", "malloc", "calloc", "cstr", "realloc"):
            return True
        if attr == "cast" and expr.args:
            return self._base_ge0(expr.args[0])
        if attr == "padd" and len(expr.args) >= 2:
            k = self._const_int(expr.args[1])
            return k is not None and k >= 0 and self._base_ge0(expr.args[0])
        return False

    def _needs_before(self, base: ast.expr, index: ast.expr) -> bool:
        """ASan: catch mv[negative], which Python treats as the last element.

        Skipped only when both the index and the pointer's base_i are >= 0.
        A constant index alone is not enough: `p -= 1; *p` has index 0 and
        base_i == -1.
        """
        if not self.asan:
            return False
        if self._index_nonneg(index) and self._base_ge0(base):
            return False
        return True

    def _index_nonneg(self, index: ast.expr) -> bool:
        v = self._const_int(index)
        if v is not None:
            return v >= 0
        return self._expr_nonneg(index)

    # -- C types from pycparser ---------------------------------------------

    def type_of(self, node: c_ast.Node) -> Ty:
        if isinstance(node, c_ast.Typename):
            return self.type_of(node.type)
        if isinstance(node, c_ast.TypeDecl):
            if isinstance(node.type, c_ast.Struct):
                return self._agg_type("struct", node.type)
            if isinstance(node.type, c_ast.Union):
                return self._agg_type("union", node.type)
            if isinstance(node.type, c_ast.Enum):
                return self._enum_type(node.type)
            if isinstance(node.type, c_ast.IdentifierType):
                return self.names_to_ty(node.type.names, node)
            self.err(f"unsupported type {type(node.type).__name__}", node)
        if isinstance(node, c_ast.PtrDecl):
            return self.pointer(self.type_of(node.type))
        if isinstance(node, c_ast.ArrayDecl):
            elem = self.type_of(node.type)
            if node.dim is None:
                return self.array(elem, None, None)
            try:
                n = self.const_eval(node.dim)
            except CError:
                return self.array(elem, None, node.dim)
            if n < 0:
                self.err("negative array size", node)
            return self.array(elem, n, None)
        if isinstance(node, c_ast.FuncDecl):
            ret = self.type_of(node.type)
            params: list[Ty] = []
            variadic = False
            if node.args is not None:
                for p in node.args.params:
                    if isinstance(p, c_ast.EllipsisParam):
                        variadic = True
                        continue
                    if self._is_void_param(p):
                        continue
                    if isinstance(p, c_ast.ID):
                        params.append(self.INT)
                        continue
                    pt = self.type_of(p.type if isinstance(p, c_ast.Decl) else p)
                    if pt.kind == "arr":
                        pt = self.pointer(pt.pointee)  # type: ignore[arg-type]
                    if pt.kind == "func":
                        pt = self.pointer(pt)
                    params.append(pt)
            return Ty("func", ret=ret, params=tuple(params), variadic=variadic, name="function")
        if isinstance(node, c_ast.IdentifierType):
            return self.names_to_ty(node.names, node)
        if isinstance(node, c_ast.Struct):
            return self._agg_type("struct", node)
        if isinstance(node, c_ast.Union):
            return self._agg_type("union", node)
        if isinstance(node, c_ast.Enum):
            return self._enum_type(node)
        self.err(f"unsupported type node {type(node).__name__}", node)
        raise AssertionError

    def _is_void_param(self, p: c_ast.Node) -> bool:
        if isinstance(p, c_ast.Typename):
            t = p.type
            return isinstance(t, c_ast.TypeDecl) and isinstance(t.type, c_ast.IdentifierType) and t.type.names == ["void"]
        if isinstance(p, c_ast.Decl) and p.name is None:
            t = p.type
            return isinstance(t, c_ast.TypeDecl) and isinstance(t.type, c_ast.IdentifierType) and t.type.names == ["void"]
        return False

    def names_to_ty(self, names: list[str], node: object) -> Ty:
        if len(names) == 1 and names[0] in self.typedefs:
            return self.typedefs[names[0]]
        if names == ["void"]:
            return self.VOID
        if "_Bool" in names:
            return self.BOOL
        if "float" in names:
            self.uses_float = True
            return self.FLOAT
        if "double" in names:
            self.uses_float = True
            return self.DOUBLE
        if "__int128" in names or "__int128_t" in names or "__uint128_t" in names:
            self.err("unsupported type '__int128'", node)
        if "struct" in names or "union" in names or "enum" in names:
            # pycparser usually hands these as Struct/Union/Enum nodes, not names.
            self.err("struct/union/enum are not in this milestone (M3)", node)
        unsigned = "unsigned" in names
        longs = names.count("long")
        if longs >= 2:
            return self.ULLONG if unsigned else self.LLONG
        if longs == 1:
            return self.ULONG if unsigned else self.LONG
        if "short" in names:
            return self.USHORT if unsigned else self.SHORT
        if "char" in names:
            if unsigned:
                return self.UCHAR
            if "signed" in names:
                return self.SCHAR
            return self.CHAR
        if "int" in names or names == ["signed"] or names == ["unsigned"] or "signed" in names or unsigned:
            return self.UINT if unsigned else self.INT
        if len(names) == 1:
            self.err(f"unknown type '{names[0]}'", node)
        self.err(f"unknown type '{' '.join(names)}'", node)
        raise AssertionError

    # -- constants ----------------------------------------------------------

    def _hex_or_oct(self, num: str) -> bool:
        return num.startswith("0x") or num.startswith("0X") or (num.startswith("0") and len(num) > 1 and num[1].isdigit())

    def _fits(self, val: int, ty: Ty) -> bool:
        if ty.signed:
            lim = 1 << (ty.bits - 1)
            return -lim <= val <= lim - 1
        return 0 <= val <= (1 << ty.bits) - 1

    def classify_int(self, tok: str, node: object | None = None) -> tuple[int, Ty]:
        s = tok.strip()
        i = len(s)
        while i and s[i - 1] in "uUlL":
            i -= 1
        num, suf = s[:i], s[i:].lower()
        try:
            if len(num) > 1 and num[0] == "0" and num[1].isdigit():
                val = int(num, 8)       # C octal: 0666 (Python's int(..., 0) wants 0o)
            elif num[:2] in ("0b", "0B"):
                val = int(num[2:], 2)
            else:
                val = int(num, 0)
        except ValueError:
            self.err(f"bad integer constant {tok}", node)
            raise
        u = "u" in suf
        lc = suf.count("l")
        if lc >= 2 and u:
            cands = [self.ULLONG]
        elif lc >= 2:
            cands = [self.LLONG, self.ULLONG]
        elif lc == 1 and u:
            cands = [self.ULONG, self.ULLONG]
        elif lc == 1:
            if self._hex_or_oct(num):
                cands = [self.LONG, self.ULONG, self.LLONG, self.ULLONG]
            else:
                cands = [self.LONG, self.LLONG]
        elif u:
            cands = [self.UINT, self.ULONG, self.ULLONG]
        elif self._hex_or_oct(num):
            cands = [self.INT, self.UINT, self.LONG, self.ULONG, self.LLONG, self.ULLONG]
        else:
            cands = [self.INT, self.LONG, self.LLONG]
        for ty in cands:
            if self._fits(val, ty):
                return val, ty
        return val, cands[-1]

    def _null_member_off(self, node: c_ast.Node) -> int | None:
        """Byte offset of `&(((T *)0)->member)`, or None if this is not that shape.

        Evaluated at compile time so offsetof does not touch a null pointer.
        """
        if not (isinstance(node, c_ast.UnaryOp) and node.op == "&"):
            return None
        ref = node.expr
        if not (isinstance(ref, c_ast.StructRef) and ref.type == "->"):
            return None
        base = ref.name
        if not isinstance(base, c_ast.Cast):
            return None
        inner = base.expr
        while isinstance(inner, c_ast.Cast):
            inner = inner.expr
        if not (isinstance(inner, c_ast.Constant) and inner.type not in ("string", "char")):
            return None
        if self.const_eval(inner) != 0:
            return None
        pty = self.type_of(base.to_type)
        if pty.kind != "ptr" or pty.pointee is None:
            return None
        sty = self.resolve(pty.pointee)
        if not self._is_agg(sty):
            return None
        field = ref.field
        fname = field.name if isinstance(field, c_ast.ID) else str(field)
        _fty, off, bf = self._field(sty, fname, node)
        if bf is not None:
            self.err('cannot take offsetof bit-field', node)
        return off

    def const_eval(self, node: c_ast.Node) -> int:
        if isinstance(node, c_ast.Constant) and node.type not in ("string", "char"):
            val, _ = self.classify_int(node.value, node)
            return val
        if isinstance(node, c_ast.Constant) and node.type == "char":
            return decode_char(node.value)
        if isinstance(node, c_ast.ID):
            sym = self.scope.lookup(node.name)
            if sym is not None and isinstance(sym.init, int):
                return sym.init
            self.err(f"'{node.name}' is not a constant", node)
        if isinstance(node, c_ast.UnaryOp):
            off = self._null_member_off(node)
            if off is not None:
                return off
            if node.op == "sizeof":
                if isinstance(node.expr, (c_ast.Typename, c_ast.TypeDecl, c_ast.PtrDecl, c_ast.ArrayDecl, c_ast.IdentifierType)):
                    return self.sizeof(self.type_of(node.expr))
                if isinstance(node.expr, c_ast.ID):
                    return self.sizeof(self.lookup(node.expr.name, node).ty)
                # sizeof expr: only its type matters; the generated code is dropped
                _e, ety = self.gen_expr(node.expr, decay=False)
                return self.sizeof(ety)
            if node.op == "_Alignof":
                if isinstance(node.expr, (c_ast.Typename, c_ast.TypeDecl, c_ast.PtrDecl, c_ast.ArrayDecl, c_ast.IdentifierType)):
                    return self.align_of(self.type_of(node.expr))
                if isinstance(node.expr, c_ast.ID):
                    return self.align_of(self.lookup(node.expr.name, node).ty)
                _e, ety = self.gen_expr(node.expr, decay=False)
                return self.align_of(ety)
            v = self.const_eval(node.expr)
            if node.op == "+":
                return v
            if node.op == "-":
                return -v
            if node.op == "~":
                return ~v
            if node.op == "!":
                return 0 if v else 1
            self.err("not a constant", node)
        if isinstance(node, c_ast.BinaryOp):
            a = self.const_eval(node.left)
            b = self.const_eval(node.right)
            op = node.op
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                if b == 0:
                    self.err("division by zero", node)
                return _cdiv(a, b)
            if op == "%":
                if b == 0:
                    self.err("division by zero", node)
                return _cmod(a, b)
            if op == "<<":
                return a << b
            if op == ">>":
                return a >> b
            if op == "&":
                return a & b
            if op == "|":
                return a | b
            if op == "^":
                return a ^ b
            if op == "<":
                return int(a < b)
            if op == ">":
                return int(a > b)
            if op == "<=":
                return int(a <= b)
            if op == ">=":
                return int(a >= b)
            if op == "==":
                return int(a == b)
            if op == "!=":
                return int(a != b)
            if op == "&&":
                return int(bool(a) and bool(b))
            if op == "||":
                return int(bool(a) or bool(b))
            self.err("not a constant", node)
        if isinstance(node, c_ast.TernaryOp):
            return self.const_eval(node.iftrue if self.const_eval(node.cond) else node.iffalse)
        if isinstance(node, c_ast.Cast):
            return self.const_eval(node.expr)
        self.err("not an integer constant", node)
        raise AssertionError

    # -- promotion / conversion ---------------------------------------------

    def promote(self, expr: ast.expr, ty: Ty) -> tuple[ast.expr, Ty]:
        if ty.kind != "int":
            return expr, ty
        if ty.rank < self.INT.rank and (ty.signed or ty.bits < 32):
            return self.conv_int(expr, ty, self.INT, True), self.INT
        return expr, ty

    def conv_int(self, expr: ast.expr, src: Ty, dst: Ty, explicit: bool) -> ast.expr:
        if src.name == dst.name and src.bits == dst.bits and src.signed == dst.signed:
            return expr
        if dst.name == "_Bool":
            return ast.IfExp(
                test=self.as_bool(expr, src),
                body=self.const(1),
                orelse=self.const(0),
            )
        if src.signed and dst.signed:
            if dst.bits < src.bits:
                vb = self.value_bits(expr)
                if vb is not None and vb <= dst.bits:
                    return expr
                if explicit:
                    return self.rt("wrap_s", [expr, self.const(dst.bits)])
                if not (self.trap or self.asan):
                    return expr
                return self.rt("narrow_s", [expr, self.const(dst.bits), self.const(dst.pretty())])
            return expr
        if src.signed and not dst.signed:
            return self.mask_n(expr, dst.bits)
        if not src.signed and dst.signed:
            # Value-preserving when dest can hold every src value; else gcc wrap.
            if dst.bits > src.bits:
                return self.mask_n(expr, src.bits)
            return self.rt("to_s", [expr, self.const(dst.bits)])
        # unsigned → unsigned. Wider dest zero-extends the source width;
        # a narrower dest wraps. Same width keeps any still-lazy debt.
        if dst.bits > src.bits:
            return self.mask_n(expr, src.bits)
        if dst.bits < src.bits:
            return self.mask_n(expr, dst.bits)
        return expr

    def convert(self, expr: ast.expr, src: Ty, dst: Ty, explicit: bool, node: object | None = None) -> ast.expr:
        if src.kind == "arr":
            expr, src = expr, self.pointer(src.pointee)  # type: ignore[arg-type]
        if src.kind == "func":
            src = self.pointer(src)
        if dst.kind == "arr":
            self.err("cannot convert to an array", node)
        if src.kind == "float" or dst.kind == "float":
            return self._convert_float(expr, src, dst, explicit, node)
        if same(src, dst) or (src.kind == dst.kind == "int" and src.signed == dst.signed and src.bits == dst.bits and src.rank == dst.rank):
            return expr
        if dst.kind == "void":
            return expr
        if dst.kind == "ptr":
            if src.kind == "ptr":
                return expr
            if src.kind == "int" and isinstance(expr, ast.Constant) and expr.value == 0:
                return self.const(0)
            if src.kind == "int":
                # integer -> pointer: the address bits (LP64), as gcc. A pointer is an
                # integer in both memory models (flat offset / tagged block address)
                return self.mask_n(self.convert(expr, src, self.ULONG, True, node), 64)
            self.err(f"cannot convert {src.pretty()} to {dst.pretty()}", node)
        if src.kind == "ptr" and dst.kind == "int":
            # pointer -> integer: the address as unsigned long, then to the target width
            if dst.name == "_Bool":
                return ast.IfExp(test=expr, body=self.const(1), orelse=self.const(0))
            return self.convert(expr, self.ULONG, dst, True, node)
        if src.kind == "int" and dst.kind == "int":
            return self.conv_int(expr, src, dst, explicit)
        if src.kind == "void":
            return expr
        self.err(f"cannot convert {src.pretty()} to {dst.pretty()}", node)
        raise AssertionError

    def uac(self, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty) -> tuple[ast.expr, ast.expr, Ty]:
        ae, at = self.promote(ae, at)
        be, bt = self.promote(be, bt)
        if at.kind != "int" or bt.kind != "int":
            self.err(f"arithmetic on {at.pretty()} and {bt.pretty()}")
        if at.signed == bt.signed and at.bits == bt.bits and at.rank == bt.rank:
            return ae, be, at
        if at.signed == bt.signed:
            win = at if (at.rank, at.bits) >= (bt.rank, bt.bits) else bt
            return self.conv_int(ae, at, win, True), self.conv_int(be, bt, win, True), win
        ut, st = (at, bt) if not at.signed else (bt, at)
        ue, se = (ae, be) if not at.signed else (be, ae)
        if ut.rank >= st.rank:
            win = ut
        elif st.bits > ut.bits:
            win = st
        else:
            win = Ty("int", bits=st.bits, signed=False, rank=st.rank, name="unsigned " + st.name)
        return (
            self.conv_int(ae, at, win, True),
            self.conv_int(be, bt, win, True),
            win,
        )

    def _convert_float(self, expr: ast.expr, src: Ty, dst: Ty, explicit: bool, node: object | None) -> ast.expr:
        self.uses_float = True
        if dst.kind == "void":
            return expr
        if dst.kind == "int":
            if src.kind != "float":
                self.err(f"cannot convert {src.pretty()} to {dst.pretty()}", node)
            return self._float_to_int(expr, src, dst)
        if dst.kind == "float":
            if src.kind not in ("float", "int"):
                self.err(f"cannot convert {src.pretty()} to {dst.pretty()}", node)
            return self._to_float_dst(expr, src, dst)
        self.err(f"cannot convert {src.pretty()} to {dst.pretty()}", node)
        raise AssertionError

    def _float_to_int(self, expr: ast.expr, src: Ty, dst: Ty) -> ast.expr:
        if dst.name == "_Bool":
            return ast.IfExp(test=self.as_bool(expr, src), body=self.const(1), orelse=self.const(0))
        iv = ast.Call(func=self.nm("int"), args=[expr], keywords=[])
        if dst.signed:
            return self.finish_store(dst, iv)
        return self.mask_n(iv, dst.bits)

    def _to_float_dst(self, expr: ast.expr, src: Ty, dst: Ty) -> ast.expr:
        if src.kind == "int" and not src.signed:
            expr = self.mask_n(expr, max(src.bits, 1))
        if dst.bits >= 64:
            return self._as_f64(expr, src)
        if src.kind == "float" and src.bits <= 32 and self.float_eval != "double":
            return expr
        return self._round_store_f32(expr)

    def _as_f64(self, expr: ast.expr, ty: Ty) -> ast.expr:
        if ty.kind == "int" and not ty.signed:
            expr = self.mask_n(expr, max(ty.bits, 1))
        if ty.kind == "float":
            return expr
        if ty.kind == "int" and isinstance(expr, ast.Constant) and type(expr.value) is int:
            return self.const(float(expr.value))
        return ast.Call(func=self.nm("float"), args=[expr], keywords=[])

    def _as_f32(self, expr: ast.expr, ty: Ty) -> ast.expr:
        self.uses_float = True
        if ty.kind == "int" and not ty.signed:
            expr = self.mask_n(expr, max(ty.bits, 1))
        if ty.kind == "float" and ty.bits <= 32:
            return expr
        if isinstance(expr, ast.Constant) and type(expr.value) in (int, float):
            if expr.value == 0 or expr.value == 1:
                return self.const(float(expr.value))
            sp = str(expr.value) if type(expr.value) is int else ast.unparse(expr)
            return self.nm(self._hoist_f32(sp, False))
        return self._np32(expr)

    def _np32(self, expr: ast.expr) -> ast.expr:
        self.uses_float = True
        return ast.Call(
            func=self.nm("_f32"),
            args=[expr],
            keywords=[],
        )

    def _round_store_f32(self, expr: ast.expr) -> ast.expr:
        self.uses_float = True
        if isinstance(expr, ast.Constant) and type(expr.value) in (int, float):
            if expr.value == 0 or expr.value == 1:
                return self.const(float(expr.value))
            sp = str(expr.value) if type(expr.value) is int else ast.unparse(expr)
            return self.nm(self._hoist_f32(sp, False))
        return self._np32(expr)

    def _hoist_f32(self, spelling: str, rounded: bool) -> str:
        key = (bool(rounded), spelling)
        got = self.f32_hoist.get(key)
        if got is not None:
            return got
        name = f"_F{len(self.f32_hoist)}"
        while name in self.used_py:
            name = f"_F{len(self.f32_hoist)}_{len(self.used_py)}"
        self.used_py.add(name)
        self.f32_hoist[key] = name
        self.uses_float = True
        return name

    def _py_num(self, spelling: str) -> ast.expr:
        sp = spelling.strip()
        if sp[:2].lower() == "0x":
            return self.const(float.fromhex(sp))
        try:
            expr = ast.parse(sp, mode="eval").body
        except SyntaxError:
            expr = self.const(float(sp))
        if isinstance(expr, ast.Constant):
            return expr
        return self.const(float(sp))

    def _gen_float_const(self, node: c_ast.Constant) -> tuple[ast.expr, Ty]:
        self.uses_float = True
        raw = node.value.strip()
        body = raw[:-1] if raw and raw[-1] in "fFlL" else raw
        if node.type == "float":
            rounded = self.float_eval == "double"
            return self.nm(self._hoist_f32(body, rounded)), self.FLOAT
        return self._py_num(body), self.DOUBLE

    def _uac_float(self, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty) -> tuple[ast.expr, ast.expr, Ty]:
        self.uses_float = True
        wide = (at.kind == "float" and at.bits >= 64) or (bt.kind == "float" and bt.bits >= 64)
        if wide:
            return self._as_f64(ae, at), self._as_f64(be, bt), self.DOUBLE
        if self.float_eval == "double":
            return self._as_f64(ae, at), self._as_f64(be, bt), self.FLOAT
        return self._as_f32(ae, at), self._as_f32(be, bt), self.FLOAT

    def _gen_float_bin(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty, node: object) -> tuple[ast.expr, Ty]:
        if op not in ("+", "-", "*", "/", "%", "<", ">", "<=", ">=", "==", "!="):
            self.err(f"'{op}' on {at.pretty()} and {bt.pretty()}", node)
        if op == "%":
            self.err("remainder is not defined on floating types", node)
        ae, be, ty = self._uac_float(ae, at, be, bt)
        produced = self._float_op(op, ae, be, ty, node)
        if op in ("<", ">", "<=", ">=", "==", "!="):
            return produced, self.INT
        return produced, ty

    def _float_op(self, op: str, ae: ast.expr, be: ast.expr, ty: Ty, node: object) -> ast.expr:
        cmp_cls = self._CMP_AST.get(op)
        if cmp_cls is not None:
            cmp = ast.Compare(left=ae, ops=[cmp_cls()], comparators=[be])
            return ast.IfExp(test=cmp, body=self.const(1), orelse=self.const(0))
        if op == "/":
            if ty.bits >= 64 or self.float_eval == "double":
                return self.rt("fdiv", [ae, be])
            self.uses_float = True
            return ast.Call(func=self.nm("_fdiv32"), args=[ae, be], keywords=[])
        arith = self._ARITH_AST.get(op)
        if arith is None:
            self.err(f"'{op}' on float", node)
        raw = ast.BinOp(left=ae, op=arith(), right=be)
        if ty.bits <= 32 and self.float_eval != "double":
            return self._np32(raw)
        return raw

    def _mem_float(self, expr: ast.expr, ty: Ty) -> ast.expr:
        return expr

    def _float_zero(self, ty: Ty) -> ast.expr:
        self.uses_float = True
        return self.const(0.0)

    def as_bool(self, expr: ast.expr, ty: Ty) -> ast.expr:
        # A comparison or &&/|| is already a condition. Do not wrap it in `!= 0`.
        if isinstance(expr, (ast.Compare, ast.BoolOp)):
            return expr
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
            return expr
        if isinstance(expr, ast.IfExp):
            # `1 if c else 0` is how && / || are lowered. The test is the condition.
            b = self._const_int(expr.body)
            o = self._const_int(expr.orelse)
            if b == 1 and o == 0:
                return expr.test
            if b == 0 and o == 1:
                return ast.UnaryOp(op=ast.Not(), operand=expr.test)
        v = self._const_int(expr)
        if v is not None:
            if ty.kind == "int" and not ty.signed:
                bits = max(ty.bits, 1)
                v = v & ((1 << bits) - 1)
            return self.const(v != 0)
        if ty.kind == "ptr":
            return expr
        if ty.kind == "int" and not ty.signed:
            return ast.Compare(
                left=self.mask_n(expr, max(ty.bits, 1)),
                ops=[ast.NotEq()],
                comparators=[self.const(0)],
            )
        if ty.kind == "int":
            return ast.Compare(left=expr, ops=[ast.NotEq()], comparators=[self.const(0)])
        return expr

    def as_logic(self, expr: ast.expr, ty: Ty) -> ast.expr:
        """0/1 int, with unsigned debt settled."""
        if ty.kind == "ptr":
            return ast.IfExp(test=expr, body=self.const(1), orelse=self.const(0))
        test = self.as_bool(expr, ty)
        return ast.IfExp(test=test, body=self.const(1), orelse=self.const(0))

    def index_expr(self, expr: ast.expr, ty: Ty) -> ast.expr:
        expr, ty = self.promote(expr, ty)
        if ty.kind == "int" and not ty.signed:
            return self.mask_n(expr, ty.bits)
        return expr

    def known_fit(self, expr: ast.expr, bits: int) -> bool:
        """True when expr is already inside the signed range of `bits`."""
        vb = self.value_bits(expr)
        if vb is not None and vb <= bits:
            return True
        if isinstance(expr, ast.Constant):
            v = expr.value
            if isinstance(v, bool):
                return True
            if isinstance(v, int):
                lo = -(1 << (bits - 1))
                hi = (1 << (bits - 1)) - 1
                return lo <= v <= hi
            return False
        if isinstance(expr, ast.Compare):
            return True
        if isinstance(expr, ast.Name):
            known = self.fit_bits.get(expr.id)
            return known is not None and known <= bits
        if isinstance(expr, ast.IfExp):
            return self.known_fit(expr.body, bits) and self.known_fit(expr.orelse, bits)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
            attr = expr.func.attr
            if attr in ("wrap_s", "to_s", "narrow_s", "fit_s") and len(expr.args) >= 2:
                b = expr.args[1]
                if isinstance(b, ast.Constant) and isinstance(b.value, int) and b.value <= bits:
                    return True
            # rd() reaches here only after a same-type convert, so the cell
            # already holds a value of this width.
            if attr == "rd":
                return True
        return False

    def finish_store(self, ty: Ty, value: ast.expr) -> ast.expr:
        if ty.kind != "int":
            return value
        if ty.name == "_Bool":
            return self.mask_n(value, 1)
        if not ty.signed:
            return self.mask_n(value, ty.bits)
        if not (self.trap or self.asan):
            return value
        if self.known_fit(value, ty.bits):
            return value
        lo = -(1 << (ty.bits - 1))
        hi = (1 << (ty.bits - 1)) - 1
        simple = isinstance(value, (ast.Name, ast.Constant))
        if simple:
            shown: ast.expr = value
            test_v: ast.expr = value
        else:
            t = self.tmp()
            shown = self.nm(t)
            test_v = self.walrus(t, value)
        msg = ast.BinOp(
            left=ast.BinOp(
                left=self.const("signed overflow: value "),
                op=ast.Add(),
                right=ast.Call(func=self.nm("str"), args=[shown], keywords=[]),
            ),
            op=ast.Add(),
            right=self.const(f" does not fit '{ty.pretty()}'"),
        )
        return ast.IfExp(
            test=ast.Compare(
                left=self.const(lo),
                ops=[ast.LtE(), ast.LtE()],
                comparators=[test_v, self.const(hi)],
            ),
            body=shown,
            orelse=self.rt("fail", [msg]),
        )

    # -- expressions --------------------------------------------------------

    def gen_expr(self, node: c_ast.Node, decay: bool = True) -> tuple[ast.expr, Ty]:
        expr, ty = self._gen(node)
        if decay and ty.kind == "arr":
            return expr, self.pointer(ty.pointee)  # type: ignore[arg-type]
        if decay and ty.kind == "func":
            return expr, self.pointer(ty)
        return expr, ty

    def _gen(self, node: c_ast.Node) -> tuple[ast.expr, Ty]:
        if isinstance(node, c_ast.Constant):
            return self.gen_const(node)
        if isinstance(node, c_ast.ID):
            return self.gen_id(node)
        if isinstance(node, c_ast.UnaryOp):
            return self.gen_unary(node)
        if isinstance(node, c_ast.BinaryOp):
            return self.gen_binary(node)
        if isinstance(node, c_ast.TernaryOp):
            return self.gen_ternary(node)
        if isinstance(node, c_ast.Cast):
            return self.gen_cast(node)
        if isinstance(node, c_ast.ArrayRef):
            lv = self.as_lvalue(node)
            if lv.ty.kind in ("arr", "struct", "union"):
                return self._lv_addr(lv), lv.ty
            return self.load(lv), lv.ty
        if isinstance(node, c_ast.Assignment):
            return self.gen_assign(node)
        if isinstance(node, c_ast.FuncCall):
            if id(node) in self._sj_subst:
                return self.nm(self._sj_subst[id(node)]), self.INT
            if self._is_setjmp_call(node):
                self.err("setjmp is supported only in an if condition (if (setjmp(jb)) / if (!setjmp(jb)) / if (setjmp(jb) == 0))", node)
            return self.gen_call(node)
        if isinstance(node, c_ast.ExprList):
            parts = []
            ty = self.INT
            for e in node.exprs:
                ee, ty = self.gen_expr(e)
                parts.append(ee)
            return self.seq(parts), ty
        if isinstance(node, c_ast.StructRef):
            lv = self.as_lvalue(node)
            if lv.ty.kind in ("arr", "struct", "union"):
                return self._lv_addr(lv), lv.ty
            return self.load(lv), lv.ty
        self.err(f"unsupported expression {type(node).__name__}", node)
        raise AssertionError

    def gen_const(self, node: c_ast.Constant) -> tuple[ast.expr, Ty]:
        if node.type == "string":
            data = decode_string(node.value)
            blob = data + b"\x00"
            expr = self._intern_str(blob)
            return expr, self.array(self.CHAR, len(blob))
        if node.type == "char":
            return self.const(decode_char(node.value)), self.INT
        if node.type in ("float", "double", "long double"):
            return self._gen_float_const(node)
        val, ty = self.classify_int(node.value, node)
        return self.const(val), ty

    def gen_id(self, node: c_ast.ID) -> tuple[ast.expr, Ty]:
        if node.name in ("__func__", "__FUNCTION__", "__PRETTY_FUNCTION__") and self.scope.lookup(node.name) is None:
            blob = (self.func or "").encode("latin1") + b"\x00"
            return self._intern_str(blob), self.array(self.CHAR, len(blob))
        sym = self.lookup(node.name, node)
        if sym.kind == "builtin" and sym.builtin in BUILTIN_OBJS.values():
            return self.rt_attr(sym.builtin), sym.ty
        if sym.kind == "enum":
            return self.const(int(sym.init)), self.INT
        if sym.kind == "func" or (sym.kind == "builtin" and (sym.builtin in BUILTIN_FUNCS.values() or sym.name in BUILTIN_FUNCS)):
            return self._fn_ref(sym), sym.ty
        if sym.escaped and sym.ty.kind in ("int", "ptr"):
            return self._tag_load(self._mem_rd(self.nm(sym.py), sym.ty), sym.ty), sym.ty
        if sym.escaped and sym.ty.kind == "float":
            loaded = self._mem_rd(self.nm(sym.py), sym.ty)
            return self._mem_float(loaded, sym.ty), sym.ty
        return self.nm(sym.py), sym.ty

    def gen_unary(self, node: c_ast.UnaryOp) -> tuple[ast.expr, Ty]:
        op = node.op
        if op == "sizeof":
            n = self.sizeof_of(node.expr)
            return self.const(n), self.SIZE
        if op == "_Alignof":
            if isinstance(node.expr, (c_ast.Typename, c_ast.TypeDecl, c_ast.PtrDecl, c_ast.ArrayDecl, c_ast.IdentifierType)):
                a = self.align_of(self.type_of(node.expr))
            elif isinstance(node.expr, c_ast.ID):
                a = self.align_of(self.lookup(node.expr.name, node).ty)
            else:
                _e, ety = self.gen_expr(node.expr, decay=False)
                a = self.align_of(ety)
            return self.const(a), self.SIZE
        if op == "&":
            off = self._null_member_off(node)
            if off is not None:
                # offsetof fold: &(((T *)0)->member) is the byte offset, never a null deref.
                return self.const(off), self.ULONG
            if isinstance(node.expr, c_ast.UnaryOp) and node.expr.op == "*":
                return self.gen_expr(node.expr.expr)
            if isinstance(node.expr, c_ast.ID):
                sym = self.lookup(node.expr.name, node.expr)
                if sym.kind == "func" or sym.ty.kind == "func":
                    return self._fn_ref(sym), self.pointer(sym.ty)
            lv = self.as_lvalue(node.expr)
            if lv.kind == "name":
                self.err("internal: address of a non-escaped scalar", node)
            return self._lv_addr(lv), self.pointer(self.resolve(lv.ty))
        if op == "*":
            lv = self.as_lvalue(node)
            if lv.kind == "func":
                assert lv.base is not None
                return lv.base, lv.ty
            return self.load(lv), lv.ty
        if op in ("++", "--", "p++", "p--"):
            return self.gen_inc(node)
        if op == "!":
            e, t = self.gen_expr(node.expr)
            return ast.IfExp(test=self.as_bool(e, t), body=self.const(0), orelse=self.const(1)), self.INT
        e, t = self.gen_expr(node.expr)
        if op == "+":
            e, t = self.promote(e, t)
            return e, t
        if t.kind == "float":
            if op == "-":
                return ast.UnaryOp(op=ast.USub(), operand=e), t
            self.err(f"unary '{op}' on {t.pretty()}", node)
        if t.kind != "int":
            self.err(f"unary '{op}' on {t.pretty()}", node)
        e, t = self.promote(e, t)
        if op == "-":
            if not self.trap:
                return ast.UnaryOp(op=ast.USub(), operand=e), t
            return self.rt("neg", [e, self.const(int(t.signed)), self.const(t.bits)]), t
        if op == "~":
            if not self.trap:
                return ast.UnaryOp(op=ast.Invert(), operand=e), t
            return self.rt("bnot", [e, self.const(int(t.signed)), self.const(t.bits)]), t
        self.err(f"unsupported unary {op}", node)
        raise AssertionError

    def sizeof_of(self, node: c_ast.Node) -> int:
        if isinstance(node, (c_ast.Typename,)):
            return self.sizeof(self.type_of(node))
        if isinstance(node, c_ast.ID):
            return self.sizeof(self.lookup(node.name, node).ty)
        if isinstance(node, c_ast.UnaryOp) and node.op == "*":
            # sizeof(*p) — type only
            if isinstance(node.expr, c_ast.ID):
                ty = self.lookup(node.expr.name, node).ty
                if ty.kind == "arr":
                    ty = self.pointer(ty.pointee)  # type: ignore[arg-type]
                if ty.kind != "ptr" or ty.pointee is None:
                    self.err("sizeof of non-pointer", node)
                return self.sizeof(self.resolve(ty.pointee))
        if isinstance(node, c_ast.ArrayRef) and isinstance(node.name, c_ast.ID):
            ty = self.lookup(node.name.name, node).ty
            if ty.kind == "arr":
                return self.sizeof(ty.pointee)  # type: ignore[arg-type]
            if ty.kind == "ptr":
                return self.sizeof(ty.pointee)  # type: ignore[arg-type]
        if isinstance(node, c_ast.StructRef):
            lv = self.as_lvalue(node)
            if lv.kind == "bf":
                self.err("cannot apply sizeof to bit-field", node)
            return self.sizeof(lv.ty)
        if isinstance(node, c_ast.Constant) and node.type == "string":
            return len(decode_string(node.value)) + 1
        # Any other operand: only its type is needed; the generated code is dropped,
        # so the operand is not evaluated (C 6.5.3.4; no VLAs here)
        _e, ety = self.gen_expr(node, decay=False)
        if ety.kind == "func":
            self.err("sizeof of a function", node)
        return self.sizeof(ety)

    def gen_binary(self, node: c_ast.BinaryOp) -> tuple[ast.expr, Ty]:
        op = node.op
        if op in ("&&", "||"):
            ae, at = self.gen_expr(node.left)
            be, bt = self.gen_expr(node.right)
            la = self.as_bool(ae, at)
            lb = self.as_bool(be, bt)
            test = ast.BoolOp(op=ast.And() if op == "&&" else ast.Or(), values=[la, lb])
            return ast.IfExp(test=test, body=self.const(1), orelse=self.const(0)), self.INT
        ae, at = self.gen_expr(node.left)
        be, bt = self.gen_expr(node.right)
        if op in ("+", "-") and (at.kind == "ptr" or bt.kind == "ptr" or at.kind == "arr" or bt.kind == "arr"):
            return self.ptr_arith(op, ae, at, be, bt, node)
        if op in ("==", "!=") and (at.kind in ("ptr", "arr") or bt.kind in ("ptr", "arr")):
            return self.ptr_eq(op, ae, at, be, bt), self.INT
        if op in ("<", ">", "<=", ">=") and (at.kind in ("ptr", "arr") or bt.kind in ("ptr", "arr")):
            return self.ptr_cmp(op, ae, at, be, bt, node), self.INT
        if op in ("<<", ">>"):
            return self.gen_shift(op, ae, at, be, bt, node)
        if at.kind == "float" or bt.kind == "float":
            return self._gen_float_bin(op, ae, at, be, bt, node)
        if at.kind != "int" or bt.kind != "int":
            self.err(f"'{op}' on {at.pretty()} and {bt.pretty()}", node)
        ae, be, ty = self.uac(ae, at, be, bt)
        produced = self.apply_bin(op, ae, be, ty)
        if op in ("<", ">", "<=", ">=", "==", "!="):
            return produced, self.INT
        return produced, ty

    def _ptr_move(self, ptr: ast.expr, idx: ast.expr, pointee: Ty) -> ast.expr:
        pointee = self.resolve(pointee)
        es = 1 if pointee.kind in ("void", "func") else self.sizeof(pointee)
        return self._padd_bytes(ptr, self._mulc(idx, es))

    def ptr_arith(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty, node: object) -> tuple[ast.expr, Ty]:
        if at.kind == "arr":
            at = self.pointer(at.pointee)  # type: ignore[arg-type]
        if bt.kind == "arr":
            bt = self.pointer(bt.pointee)  # type: ignore[arg-type]
        if op == "+" and at.kind == "ptr" and bt.kind == "int":
            return self._ptr_move(ae, self.index_expr(be, bt), at.pointee), at  # type: ignore[arg-type]
        if op == "+" and bt.kind == "ptr" and at.kind == "int":
            return self._ptr_move(be, self.index_expr(ae, at), bt.pointee), bt  # type: ignore[arg-type]
        if op == "-" and at.kind == "ptr" and bt.kind == "int":
            idx = self.index_expr(be, bt)
            neg = ast.UnaryOp(op=ast.USub(), operand=idx)
            return self._ptr_move(ae, neg, at.pointee), at  # type: ignore[arg-type]
        if op == "-" and at.kind == "ptr" and bt.kind == "ptr":
            pe = self.resolve(at.pointee) if at.pointee else self.VOID
            es = 1 if pe.kind in ("void", "func") else self.sizeof(pe)
            if self.asan:
                diff: ast.expr = self.rt("psub", [ae, be, self.const(es)])
            else:
                diff = ast.BinOp(left=ae, op=ast.Sub(), right=be)
                if es != 1:
                    diff = ast.BinOp(left=diff, op=ast.FloorDiv(), right=self.const(es))
            return diff, self.LONG
        self.err("invalid pointer arithmetic", node)
        raise AssertionError

    def ptr_eq(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty) -> ast.expr:
        cmp_op = ast.Eq() if op == "==" else ast.NotEq()
        return ast.IfExp(
            test=ast.Compare(left=ae, ops=[cmp_op], comparators=[be]),
            body=self.const(1),
            orelse=self.const(0),
        )

    def ptr_cmp(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty, node: object) -> ast.expr:
        if at.kind == "arr":
            at = self.pointer(at.pointee)  # type: ignore[arg-type]
        if bt.kind == "arr":
            bt = self.pointer(bt.pointee)  # type: ignore[arg-type]
        if at.kind != "ptr" or bt.kind != "ptr":
            self.err(f"'{op}' on {at.pretty()} and {bt.pretty()}", node)
        if self.asan:
            return self.rt("pcmp", [self.const(op), ae, be])
        cmp_map = {"<": ast.Lt(), ">": ast.Gt(), "<=": ast.LtE(), ">=": ast.GtE()}
        return ast.IfExp(
            test=ast.Compare(left=ae, ops=[cmp_map[op]], comparators=[be]),
            body=self.const(1),
            orelse=self.const(0),
        )

    def gen_shift(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty, node: object) -> tuple[ast.expr, Ty]:
        if at.kind != "int" or bt.kind != "int":
            self.err("shift of non-integer", node)
        ae, at = self.promote(ae, at)
        be, bt = self.promote(be, bt)
        if not bt.signed:
            be = self.mask_n(be, bt.bits)
        cv = self._shift_count_const(be)
        if cv is not None and (cv < 0 or cv >= at.bits):
            self.err("shift exponent out of range", node)
        if self.trap:
            method = "shl" if op == "<<" else "shr"
            return self.rt(method, [ae, be, self.const(int(at.signed)), self.const(at.bits)]), at
        if self.asan and cv is None:
            be = self._check_shift_count(be, at.bits)
        if op == ">>":
            left = ae if at.signed else self.mask_n(ae, at.bits)
            return ast.BinOp(left=left, op=ast.RShift(), right=be), at
        return ast.BinOp(left=ae, op=ast.LShift(), right=be), at

    def _shift_count_const(self, expr: ast.expr) -> int | None:
        v = self._const_int(expr)
        if v is not None:
            return v
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.USub):
            inner = self._const_int(expr.operand)
            if inner is not None:
                return -inner
        return None

    def _check_shift_count(self, be: ast.expr, bits: int) -> ast.expr:
        """0 <= n < bits, or the same runtime error as rt.shcount. n runs once."""
        t = self.tmp()
        return ast.IfExp(
            test=ast.Compare(
                left=self.const(0),
                ops=[ast.LtE(), ast.Lt()],
                comparators=[self.walrus(t, be), self.const(bits)],
            ),
            body=self.nm(t),
            orelse=self.rt("fail", [self.const("shift exponent out of range")]),
        )

    _CMP_AST = {
        "<": ast.Lt,
        ">": ast.Gt,
        "<=": ast.LtE,
        ">=": ast.GtE,
        "==": ast.Eq,
        "!=": ast.NotEq,
    }
    _ARITH_AST = {
        "+": ast.Add,
        "-": ast.Sub,
        "*": ast.Mult,
        "&": ast.BitAnd,
        "|": ast.BitOr,
        "^": ast.BitXor,
    }

    def apply_bin(self, op: str, ae: ast.expr, be: ast.expr, ty: Ty) -> ast.expr:
        """Signed ops are Python operators. Unsigned + - * << ~ - stay lazy;
        the C width is applied at observation points.

        --trap keeps the checked runtime helpers. Division toward zero stays a
        helper because Python // floors.
        """
        av = self._const_int(ae)
        bv = self._const_int(be)
        if av is not None and bv is not None and (not self.trap or op in self._CMP_AST):
            folded = self._fold_bin(op, av, bv, ty)
            if folded is not None:
                return self.const(folded)
        cmp_cls = self._CMP_AST.get(op)
        if cmp_cls is not None:
            if not ty.signed:
                ae = self.mask_n(ae, ty.bits)
                be = self.mask_n(be, ty.bits)
            return ast.Compare(left=ae, ops=[cmp_cls()], comparators=[be])
        if self.trap:
            method = {
                "+": "add",
                "-": "sub",
                "*": "mul",
                "/": "div",
                "%": "mod",
                "&": "band",
                "|": "bor",
                "^": "bxor",
            }[op]
            return self.rt(method, [ae, be, self.const(int(ty.signed)), self.const(ty.bits)])
        if op == "/":
            if ty.signed:
                return self.rt("div", [ae, be, self.const(1), self.const(ty.bits)])
            return ast.BinOp(
                left=self.mask_n(ae, ty.bits),
                op=ast.FloorDiv(),
                right=self.mask_n(be, ty.bits),
            )
        if op == "%":
            if ty.signed:
                if bv is not None and bv > 0:
                    is_pow2 = (bv & (bv - 1)) == 0
                    if self._expr_nonneg(ae):
                        if is_pow2:
                            return ast.BinOp(left=ae, op=ast.BitAnd(), right=self.const(bv - 1))
                        return ast.BinOp(left=ae, op=ast.Mod(), right=self.const(bv))
                    if isinstance(ae, ast.Name):
                        ref = self.nm(ae.id)
                        test_lhs: ast.expr = self.nm(ae.id)
                    else:
                        t = self.tmp()
                        ref = self.nm(t)
                        test_lhs = self.walrus(t, ae)
                    if is_pow2:
                        m = self.const(bv - 1)
                        pos = ast.BinOp(left=ref, op=ast.BitAnd(), right=m)
                        neg = ast.UnaryOp(
                            op=ast.USub(),
                            operand=ast.BinOp(
                                left=ast.UnaryOp(op=ast.USub(), operand=self.nm(ref.id)),
                                op=ast.BitAnd(),
                                right=self.const(bv - 1),
                            ),
                        )
                    else:
                        c = self.const(bv)
                        pos = ast.BinOp(left=ref, op=ast.Mod(), right=c)
                        neg = ast.UnaryOp(
                            op=ast.USub(),
                            operand=ast.BinOp(
                                left=ast.UnaryOp(op=ast.USub(), operand=self.nm(ref.id)),
                                op=ast.Mod(),
                                right=self.const(bv),
                            ),
                        )
                    return ast.IfExp(
                        test=ast.Compare(left=test_lhs, ops=[ast.GtE()], comparators=[self.const(0)]),
                        body=pos,
                        orelse=neg,
                    )
                return self.rt("mod", [ae, be, self.const(1), self.const(ty.bits)])
            return ast.BinOp(
                left=self.mask_n(ae, ty.bits),
                op=ast.Mod(),
                right=self.mask_n(be, ty.bits),
            )
        raw = ast.BinOp(left=ae, op=self._ARITH_AST[op](), right=be)
        return raw

    def _fold_bin(self, op: str, a: int, b: int, ty: Ty) -> int | None:
        if op in ("/", "%") and b == 0:
            return None
        if op in ("<<", ">>") and b < 0:
            return None
        if not ty.signed:
            m = (1 << ty.bits) - 1
            a &= m
            b &= m
        try:
            if op == "+":
                r = a + b
            elif op == "-":
                r = a - b
            elif op == "*":
                r = a * b
            elif op == "/":
                r = _cdiv(a, b)
            elif op == "%":
                r = _cmod(a, b)
            elif op == "&":
                r = a & b
            elif op == "|":
                r = a | b
            elif op == "^":
                r = a ^ b
            elif op == "<":
                return int(a < b)
            elif op == ">":
                return int(a > b)
            elif op == "<=":
                return int(a <= b)
            elif op == ">=":
                return int(a >= b)
            elif op == "==":
                return int(a == b)
            elif op == "!=":
                return int(a != b)
            else:
                return None
        except (OverflowError, ValueError):
            return None
        if not ty.signed and op not in ("<", ">", "<=", ">=", "==", "!="):
            return r & ((1 << ty.bits) - 1)
        return r

    def gen_ternary(self, node: c_ast.TernaryOp) -> tuple[ast.expr, Ty]:
        ce, ct = self.gen_expr(node.cond)
        ae, at = self.gen_expr(node.iftrue)
        be, bt = self.gen_expr(node.iffalse)
        if at.kind == "int" and bt.kind == "int":
            ae2, be2, ty = self.uac(ae, at, be, bt)
            ae, be, at, bt = ae2, be2, ty, ty
        elif at.kind == "ptr" or bt.kind == "ptr":
            ty = at if at.kind == "ptr" else bt
            if at.kind != "ptr" and isinstance(ae, ast.Constant) and ae.value == 0:
                ae = self.const(0)
            if bt.kind != "ptr" and isinstance(be, ast.Constant) and be.value == 0:
                be = self.const(0)
            at = bt = ty
        elif at.kind == "float" or bt.kind == "float":
            ae, be, ty = self._uac_float(ae, at, be, bt)
        else:
            ty = at
        return ast.IfExp(test=self.as_bool(ce, ct), body=ae, orelse=be), ty

    def gen_cast(self, node: c_ast.Cast) -> tuple[ast.expr, Ty]:
        dst = self.type_of(node.to_type)
        e, t = self.gen_expr(node.expr)
        return self.convert(e, t, dst, True, node), dst

    def as_lvalue(self, node: c_ast.Node) -> LV:
        if isinstance(node, c_ast.ID):
            sym = self.lookup(node.name, node)
            ty = self.resolve(sym.ty)
            if ty.kind == "arr":
                self.err("array is not assignable", node)
            if ty.kind == "func":
                self.err("function is not assignable", node)
            if self._is_agg(ty):
                return LV("addr", ty, py=sym.py, sym=sym, base=self.nm(sym.py), index=self.const(0))
            if sym.escaped and ty.kind in ("int", "ptr"):
                return LV("mem", ty, py=sym.py, sym=sym, base=self.nm(sym.py), index=self.const(0))
            if sym.escaped and ty.kind == "float":
                return LV("mem", ty, py=sym.py, sym=sym, base=self.nm(sym.py), index=self.const(0))
            return LV("name", ty, py=sym.py, sym=sym)
        if isinstance(node, c_ast.UnaryOp) and node.op == "*":
            e, t = self.gen_expr(node.expr)
            if t.kind != "ptr" or t.pointee is None:
                self.err("not a pointer", node)
            pointee = self.resolve(t.pointee)
            if pointee.kind == "func":
                return LV("func", pointee, base=e, index=self.const(0))
            if pointee.kind in ("void", "opaque"):
                self.err(f"cannot dereference {t.pretty()}", node)
            if pointee.kind in ("struct", "union", "arr"):
                return LV("addr", pointee, base=e, index=self.const(0))
            return LV("mem", pointee, base=e, index=self.const(0))
        if isinstance(node, c_ast.ArrayRef):
            be, bt = self.gen_expr(node.name)
            ie, it = self.gen_expr(node.subscript)
            if bt.kind == "arr":
                bt = self.pointer(bt.pointee)  # type: ignore[arg-type]
            if it.kind == "arr":
                it = self.pointer(it.pointee)  # type: ignore[arg-type]
            if bt.kind != "ptr" and it.kind == "ptr":
                be, ie, bt, it = ie, be, it, bt
            return self._index_lv(be, bt, self.index_expr(ie, it), node)
        if isinstance(node, c_ast.StructRef):
            fname = node.field.name if isinstance(node.field, c_ast.ID) else str(node.field)
            if node.type == "->":
                be, bt = self.gen_expr(node.name)
                if bt.kind == "arr":
                    bt = self.pointer(bt.pointee)  # type: ignore[arg-type]
                if bt.kind != "ptr" or bt.pointee is None:
                    self.err("member reference is not a pointer", node)
                sty = self.resolve(bt.pointee)
                if not self._is_agg(sty):
                    self.err("member reference is not a pointer to a structure", node)
                base = be
                fty, off, bf = self._field(sty, fname, node)
                return self._member_lv(base, fty, off, bf)
            loc = self._struct_loc(node.name)
            fty, off, bf = self._field(loc.ty, fname, node)
            return self._member_lv(self._lv_addr(loc), fty, off, bf)
        self.err("not an lvalue", node)
        raise AssertionError

    def _tag_load(self, expr: ast.expr, ty: Ty, base_py: str | None = None) -> ast.expr:
        """A cell load is already in range: 'H' is 0..65535, 'b' is -128..127.

        A local array whose address never escapes keeps a max-abs of what was
        stored, so a later sum can see that the elements are small.
        """
        if ty.kind != "int":
            return expr
        tight: int | None = None
        if ty.signed and base_py is not None:
            if base_py in self.cell_abs and self.cell_abs[base_py] is not None:
                tight = self._signed_bits(self.cell_abs[base_py])
        if ty.signed:
            self.bounded[id(expr)] = tight if tight is not None else ty.bits
        else:
            self.bounded[id(expr)] = ty.bits + 1
            self.nonneg_expr.add(id(expr))
        return expr

    def _lv_mem_addr(self, lv: LV) -> ast.expr:
        assert lv.base is not None and lv.index is not None
        es = self._mem_es(lv.ty)
        return self._padd_bytes(lv.base, self._mulc(lv.index, es))

    def load(self, lv: LV) -> ast.expr:
        if lv.kind == "name":
            assert lv.py is not None
            return self.nm(lv.py)
        if lv.kind == "func":
            assert lv.base is not None
            return lv.base
        if lv.kind == "addr":
            return self._lv_addr(lv)
        if lv.kind == "pref":
            assert lv.base is not None and lv.index is not None
            return self._mem_rd(self._padd_bytes(lv.base, lv.index), lv.ty)
        if lv.kind == "bf":
            assert lv.base is not None and lv.index is not None and lv.bf is not None
            bit_off, width = lv.bf
            signed = 1 if (lv.ty.signed and lv.ty.name != "_Bool") else 0
            return self.rt("bf_rd", [lv.base, lv.index, self.const(bit_off), self.const(width), self.const(signed)])
        if lv.kind == "byte":
            assert lv.base is not None and lv.index is not None
            return self._mem_float(self._tag_load(self._byte_load(lv.base, lv.index, lv.ty), lv.ty), lv.ty)
        assert lv.base is not None and lv.index is not None
        if lv.ty.kind in ("arr", "struct", "union"):
            return self._lv_addr(lv)
        base_py = lv.base.id if isinstance(lv.base, ast.Name) else None
        loaded = self._mem_rd(self._lv_mem_addr(lv), lv.ty)
        if lv.ty.kind in ("ptr", "func"):
            return loaded
        return self._mem_float(self._tag_load(loaded, lv.ty, base_py=base_py), lv.ty)

    def _bind(self, expr: ast.expr) -> tuple[list[ast.expr], ast.expr]:
        """Evaluate expr once. Returns prefix walruses and a pure name or the expr."""
        if self._simple(expr):
            return [], expr
        t = self.tmp()
        return [self.walrus(t, expr)], self.nm(t)

    def _simple(self, e: ast.expr) -> bool:
        return isinstance(e, (ast.Name, ast.Constant))

    def store(self, lv: LV, value: ast.expr) -> ast.expr:
        if self._is_int(lv.ty):
            value = self.finish_store(lv.ty, value)
        if lv.kind == "name" and lv.py is not None:
            self.note_stored(lv.py, lv.ty, value)
        if lv.kind == "name":
            assert lv.py is not None and lv.sym is not None
            if lv.sym.kind in ("global", "static"):
                self.globals_assigned.add(lv.py)
            return self.walrus(lv.py, value)
        if lv.kind == "pref":
            assert lv.base is not None and lv.index is not None
            return self._mem_wr(self._padd_bytes(lv.base, lv.index), lv.ty, value)
        if lv.kind == "bf":
            assert lv.base is not None and lv.index is not None and lv.bf is not None
            bit_off, width = lv.bf
            signed = 1 if (lv.ty.signed and lv.ty.name != "_Bool") else 0
            return self.rt("bf_wr", [lv.base, lv.index, self.const(bit_off), self.const(width), self.const(signed), value])
        if lv.kind == "byte":
            assert lv.base is not None and lv.index is not None
            return self._byte_store_expr(lv.base, lv.index, lv.ty, value)
        if lv.kind == "addr":
            n = self.sizeof(self.resolve(lv.ty))
            return self.rt("memcpy", [self._lv_addr(lv), value, self.const(n)])
        assert lv.base is not None and lv.index is not None
        self._note_cell(lv.base, value)
        return self._mem_wr(self._lv_mem_addr(lv), lv.ty, value)

    def store_stmts(self, lv: LV, value: ast.expr) -> list[ast.stmt]:
        if self._is_int(lv.ty):
            value = self.finish_store(lv.ty, value)
        if lv.kind == "name":
            assert lv.py is not None and lv.sym is not None
            self.note_stored(lv.py, lv.ty, value)
            if lv.sym.kind in ("global", "static"):
                self.globals_assigned.add(lv.py)
            return [ast.Assign(targets=[self.nm(lv.py, ast.Store())], value=value)]
        if lv.kind == "pref":
            assert lv.base is not None and lv.index is not None
            return [self._mem_wr_stmt(self._padd_bytes(lv.base, lv.index), lv.ty, value)]
        if lv.kind == "bf":
            assert lv.base is not None and lv.index is not None and lv.bf is not None
            bit_off, width = lv.bf
            signed = 1 if (lv.ty.signed and lv.ty.name != "_Bool") else 0
            return [ast.Expr(value=self.rt("bf_wr", [lv.base, lv.index, self.const(bit_off), self.const(width), self.const(signed), value]))]
        if lv.kind == "byte":
            assert lv.base is not None and lv.index is not None
            return self._byte_store_stmts(lv.base, lv.index, lv.ty, value)
        if lv.kind == "addr":
            n = self.sizeof(self.resolve(lv.ty))
            return [ast.Expr(value=self.rt("memcpy", [self._lv_addr(lv), value, self.const(n)]))]
        assert lv.base is not None and lv.index is not None
        self._note_cell(lv.base, value)
        return [self._mem_wr_stmt(self._lv_mem_addr(lv), lv.ty, value)]

    def _note_cell(self, base: ast.expr, value: ast.expr) -> None:
        if not isinstance(base, ast.Name) or base.id not in self.cell_abs:
            return
        if self.cell_abs[base.id] is None:
            return
        bound = self._expr_abs(value)
        if bound is None:
            self.cell_abs[base.id] = None
        else:
            self.cell_abs[base.id] = max(self.cell_abs[base.id] or 0, bound)

    def _expr_abs(self, expr: ast.expr) -> int | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            return abs(expr.value)
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, (ast.UAdd, ast.USub)):
            return self._expr_abs(expr.operand)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitAnd):
            for side in (expr.left, expr.right):
                c = self._const_int(side)
                if c is not None and c >= 0:
                    return c
        return None

    def gen_assign_stmts(self, node: c_ast.Assignment) -> list[ast.stmt]:
        lv = self.as_lvalue(node.lvalue)
        if self._is_agg(lv.ty):
            if node.op != "=":
                self.err("compound assignment of a structure", node)
            pinned, base_e, idx_e = self.pin(lv)
            rhs, rt = self.gen_expr(node.rvalue)
            if not self._is_agg(rt):
                self.err("assignment from a non-structure", node)
            use = LV(lv.kind, lv.ty, lv.py, lv.sym, base_e, idx_e, lv.bf)
            return [ast.Expr(value=p) for p in pinned] + self.store_stmts(use, rhs)
        pinned, base_e, idx_e = self.pin(lv)
        stmts: list[ast.stmt] = [ast.Expr(value=p) for p in pinned]
        rhs, rt = self.gen_expr(node.rvalue)
        use = LV(lv.kind, lv.ty, lv.py, lv.sym, base_e, idx_e, lv.bf)
        if node.op == "=":
            val = self.convert(rhs, rt, lv.ty, False, node)
        else:
            old = self.load(use)
            combined, cty = self.combine(node.op[:-1], old, lv.ty, rhs, rt, node)
            val = self.convert(combined, cty, lv.ty, False, node)
        stmts.extend(self.store_stmts(use, val))
        return stmts

    def gen_assign(self, node: c_ast.Assignment) -> tuple[ast.expr, Ty]:
        lv = self.as_lvalue(node.lvalue)
        # Evaluate RHS after pinning a complex lvalue so `a[i++] = f()` order
        # is lvalue first (C does not sequence them; we pick left then right).
        pinned, base_e, idx_e = self.pin(lv)
        rhs, rt = self.gen_expr(node.rvalue)
        use = LV(lv.kind, lv.ty, lv.py, lv.sym, base_e, idx_e, lv.bf)
        if self._is_agg(lv.ty):
            if node.op != "=":
                self.err("compound assignment of a structure", node)
            if not self._is_agg(rt):
                self.err("assignment from a non-structure", node)
            return self.seq(pinned + [self.store(use, rhs)]), lv.ty
        if node.op == "=":
            val = self.convert(rhs, rt, lv.ty, False, node)
            return self.seq(pinned + [self.store(use, val)]), lv.ty
        # compound: read, operate, store. lvalue already pinned.
        old = self.load(use)
        op = node.op[:-1]  # '+=' -> '+'
        fake = c_ast.BinaryOp(op, c_ast.ID("__lhs"), c_ast.ID("__rhs"))
        # Build the operation from already-generated exprs.
        combined, cty = self.combine(op, old, lv.ty, rhs, rt, node)
        val = self.convert(combined, cty, lv.ty, False, node)
        return self.seq(pinned + [self.store(use, val)]), lv.ty

    def pin(self, lv: LV) -> tuple[list[ast.expr], ast.expr | None, ast.expr | None]:
        if lv.kind == "name":
            return [], None, None
        assert lv.base is not None and lv.index is not None
        parts: list[ast.expr] = []
        base, index = lv.base, lv.index
        if not self._simple(base):
            tb = self.tmp()
            parts.append(self.walrus(tb, base))
            base = self.nm(tb)
        if not self._simple(index):
            ti = self.tmp()
            parts.append(self.walrus(ti, index))
            index = self.nm(ti)
        return parts, base, index

    def combine(self, op: str, ae: ast.expr, at: Ty, be: ast.expr, bt: Ty, node: object) -> tuple[ast.expr, Ty]:
        saved = c_ast.BinaryOp(op, node, node)  # coord carrier only
        saved.coord = getattr(node, "coord", None)
        # Reuse gen_binary's runtime calls by inlining the same decisions.
        if op in ("<<", ">>"):
            return self.gen_shift(op, ae, at, be, bt, node)
        if op in ("+", "-") and (
            at.kind in ("ptr", "arr") or bt.kind in ("ptr", "arr")
        ):
            return self.ptr_arith(op, ae, at, be, bt, node)
        if at.kind == "float" or bt.kind == "float":
            return self._gen_float_bin(op, ae, at, be, bt, node)
        if at.kind != "int" or bt.kind != "int":
            self.err(f"'{op}' on {at.pretty()}", node)
        ae2, be2, ty = self.uac(ae, at, be, bt)
        return self.apply_bin(op, ae2, be2, ty), ty

    def gen_inc(self, node: c_ast.UnaryOp) -> tuple[ast.expr, Ty]:
        prefix = node.op in ("++", "--")
        delta = 1 if node.op in ("++", "p++") else -1
        lv = self.as_lvalue(node.expr)
        pinned, base_e, idx_e = self.pin(lv)
        use = LV(lv.kind, lv.ty, lv.py, lv.sym, base_e, idx_e, lv.bf)
        old = self.load(use)
        t = self.tmp()
        one = self.const(1)
        if delta > 0:
            new, nty = self.combine("+", self.nm(t), lv.ty, one, self.INT, node)
        else:
            new, nty = self.combine("-", self.nm(t), lv.ty, one, self.INT, node)
        new = self.convert(new, nty, lv.ty, False, node)
        parts = pinned + [self.walrus(t, old), self.store(use, new)]
        if prefix:
            # value is the stored one; store() expression is the new value
            return self.seq(parts), lv.ty
        parts.append(self.nm(t))
        return self.seq(parts), lv.ty

    def gen_call(self, node: c_ast.FuncCall) -> tuple[ast.expr, Ty]:
        args = list(node.args.exprs) if node.args else []
        if isinstance(node.name, c_ast.ID):
            sym = self.lookup(node.name.name, node)
            # only the builtin itself: a local / parameter / user function may share
            # a libc name (a function pointer called 'write', a parameter 'index')
            if sym.kind == "builtin" and (sym.name in BUILTIN_FUNCS or sym.builtin):
                meth = BUILTIN_FUNCS.get(sym.name) or sym.builtin
                assert meth
                return self.gen_builtin(meth, args, node)
            if sym.kind == "func" or sym.ty.kind == "func":
                return self._call_func(self.nm(sym.py), sym.ty, args, node, sym.name)
            callee, cty = self.gen_id(node.name)
        else:
            callee, cty = self.gen_expr(node.name)
        fty = self._as_func(cty, node)
        self.uses_ftab = True
        fn_expr = ast.Subscript(value=self.nm("_FTAB"), slice=callee, ctx=ast.Load())
        return self._call_func(fn_expr, fty, args, node, None)

    def _call_func(self, callee: ast.expr, fty: Ty, args: list, node: object, name: str | None) -> tuple[ast.expr, Ty]:
        assert fty.ret is not None and fty.params is not None
        who = name or "function"
        if not fty.variadic and len(args) != len(fty.params):
            self.err(f"'{who}' expects {len(fty.params)} arguments, got {len(args)}", node)
        if fty.variadic and len(args) < len(fty.params):
            self.err(f"too few arguments to '{who}'", node)
        call_args: list[ast.expr] = []
        for i, a in enumerate(args):
            e, t = self.gen_expr(a)
            if i < len(fty.params):
                pty = fty.params[i]
                if self._is_agg(pty):
                    if not self._is_agg(t):
                        self.err("passing a non-structure to a structure parameter", a)
                    # The callee copies. Pass the address of this object.
                    call_args.append(e)
                else:
                    call_args.append(self._observe_arg(self.convert(e, t, pty, False, a), pty))
            else:
                call_args.append(self.vararg(e, t))
        return ast.Call(func=callee, args=call_args, keywords=[]), fty.ret

    def _observe_arg(self, e: ast.expr, ty: Ty) -> ast.expr:
        """A parameter is stored as if it already fits. Unsigned debt ends here."""
        if ty.kind == "int" and not ty.signed:
            return self.mask_n(e, ty.bits)
        return e

    def vararg(self, e: ast.expr, t: Ty) -> ast.expr:
        if t.kind in ("ptr", "func") or self._is_agg(t):
            return e
        if t.kind == "float":
            return e
        e, t = self.promote(e, t)
        if t.kind == "int" and not t.signed:
            return self.mask_n(e, t.bits)
        return e

    def gen_builtin(self, meth: str, args: list[c_ast.Node], node: c_ast.Node) -> tuple[ast.expr, Ty]:
        def arg(i: int) -> tuple[ast.expr, Ty]:
            if i >= len(args):
                self.err(f"{meth} is missing an argument", node)
            return self.gen_expr(args[i])

        def narg(i: int, dst: Ty) -> ast.expr:
            e, t = arg(i)
            return self.convert(e, t, dst, False, args[i])

        VP = self.pointer(self.VOID)
        CP = self.pointer(self.CHAR)
        if meth == "printf":
            if not args:
                self.err("printf needs a format", node)
            if isinstance(args[0], c_ast.Constant) and args[0].type == "string":
                raw = decode_string(args[0].value)
                fname, lit = self._intern_fmt(raw)
                rest = [self.vararg(*self.gen_expr(a)) for a in args[1:]]
                if lit is not None and not rest:
                    return self.rt("write_stdout_lit", [self.const(lit)]), self.INT
                if fname is not None:
                    return self.rt("printf_p", [self.nm(fname), *rest]), self.INT
                return self.rt("printf", [self.const(raw), *rest]), self.INT
            fmt, _ = arg(0)
            rest = [self.vararg(*self.gen_expr(a)) for a in args[1:]]
            return self.rt("printf", [fmt, *rest]), self.INT
        if meth == "fprintf":
            stream, _ = arg(0)
            if len(args) >= 2 and isinstance(args[1], c_ast.Constant) and args[1].type == "string":
                raw = decode_string(args[1].value)
                fname, lit = self._intern_fmt(raw)
                rest = [self.vararg(*self.gen_expr(a)) for a in args[2:]]
                if lit is not None and not rest:
                    return self.rt("write_lit", [stream, self.const(lit)]), self.INT
                if fname is not None:
                    return self.rt("fprintf_p", [stream, self.nm(fname), *rest]), self.INT
                return self.rt("fprintf", [stream, self.const(raw), *rest]), self.INT
            fmt, _ = arg(1)
            rest = [self.vararg(*self.gen_expr(a)) for a in args[2:]]
            return self.rt("fprintf", [stream, fmt, *rest]), self.INT
        if meth == "sprintf":
            dst = narg(0, CP)
            if len(args) >= 2 and isinstance(args[1], c_ast.Constant) and args[1].type == "string":
                raw = decode_string(args[1].value)
                fname, _ = self._intern_fmt(raw)
                rest = [self.vararg(*self.gen_expr(a)) for a in args[2:]]
                if fname is not None:
                    return self.rt("sprintf_p", [dst, self.nm(fname), *rest]), self.INT
                return self.rt("sprintf", [dst, self.const(raw), *rest]), self.INT
            fmt, _ = arg(1)
            rest = [self.vararg(*self.gen_expr(a)) for a in args[2:]]
            return self.rt("sprintf", [dst, fmt, *rest]), self.INT
        if meth == "snprintf":
            dst = narg(0, CP)
            n = narg(1, self.SIZE)
            if len(args) >= 3 and isinstance(args[2], c_ast.Constant) and args[2].type == "string":
                raw = decode_string(args[2].value)
                fname, _ = self._intern_fmt(raw)
                rest = [self.vararg(*self.gen_expr(a)) for a in args[3:]]
                if fname is not None:
                    return self.rt("snprintf_p", [dst, n, self.nm(fname), *rest]), self.INT
                return self.rt("snprintf", [dst, n, self.const(raw), *rest]), self.INT
            fmt, _ = arg(2)
            rest = [self.vararg(*self.gen_expr(a)) for a in args[3:]]
            return self.rt("snprintf", [dst, n, fmt, *rest]), self.INT
        if meth == "puts":
            if args and isinstance(args[0], c_ast.Constant) and args[0].type == "string":
                return self.rt("puts_lit", [self.const(decode_string(args[0].value) + b"\n")]), self.INT
            return self.rt("puts", [narg(0, CP)]), self.INT
        if meth == "putchar":
            return self.rt("putchar", [narg(0, self.INT)]), self.INT
        if meth == "getchar":
            return self.rt("getchar", []), self.INT
        if meth == "malloc":
            return self.rt("malloc", [narg(0, self.SIZE), self.cline(node)]), VP
        if meth == "calloc":
            return self.rt("calloc", [narg(0, self.SIZE), narg(1, self.SIZE), self.cline(node)]), VP
        if meth == "realloc":
            e, t = arg(0)
            if not (isinstance(e, ast.Constant) and e.value == 0):
                e = self.convert(e, t, VP, False, args[0])
            return self.rt("realloc", [e, narg(1, self.SIZE), self.cline(node)]), VP
        if meth == "free":
            e, t = arg(0)
            if not (isinstance(e, ast.Constant) and e.value == 0):
                e = self.convert(e, t, VP, False, args[0])
            return self.rt("free", [e, self.cline(node)]), self.VOID
        if meth in ("memcpy", "memmove", "memset"):
            d, _ = arg(0)
            if meth == "memset":
                return self.rt("memset", [d, narg(1, self.INT), narg(2, self.SIZE)]), VP
            s, _ = arg(1)
            return self.rt(meth, [d, s, narg(2, self.SIZE)]), VP
        if meth == "memcmp":
            a, _ = arg(0)
            b, _ = arg(1)
            return self.rt("memcmp", [a, b, narg(2, self.SIZE)]), self.INT
        if meth == "strlen":
            return self.rt("strlen", [narg(0, CP)]), self.SIZE
        if meth in ("strcmp", "strncmp", "strcpy", "strncpy", "strcat", "strchr", "strstr"):
            a = narg(0, CP)
            if meth == "strchr":
                return self.rt("strchr", [a, narg(1, self.INT)]), CP
            b = narg(1, CP)
            if meth in ("strncmp", "strncpy"):
                return self.rt(meth, [a, b, narg(2, self.SIZE)]), (self.INT if meth == "strncmp" else CP)
            ret = self.INT if meth == "strcmp" else CP
            return self.rt(meth, [a, b]), ret
        if meth == "atoi":
            return self.rt("atoi", [narg(0, CP)]), self.INT
        if meth == "cabs":
            return self.rt("cabs", [narg(0, self.INT)]), self.INT
        if meth == "clabs":
            return self.rt("clabs", [narg(0, self.LONG)]), self.LONG
        if meth == "cexit":
            return self.rt("cexit", [narg(0, self.INT)]), self.VOID
        if meth == "cabort":
            return self.rt("cabort", []), self.VOID
        if meth == "crand":
            return self.rt("crand", []), self.INT
        if meth == "csrand":
            return self.rt("csrand", [narg(0, self.UINT)]), self.VOID
        if meth == "fopen":
            return self.rt("fopen", [narg(0, CP), narg(1, CP)]), self.pointer(Ty("opaque", name="FILE"))
        if meth == "fclose":
            e, _ = arg(0)
            return self.rt("fclose", [e]), self.INT
        if meth == "fgetc":
            e, _ = arg(0)
            return self.rt("fgetc", [e]), self.INT
        if meth == "fputc":
            return self.rt("fputc", [narg(0, self.INT), arg(1)[0]]), self.INT
        if meth in ("fread", "fwrite"):
            p, _ = arg(0)
            return self.rt(meth, [p, narg(1, self.SIZE), narg(2, self.SIZE), arg(3)[0]]), self.SIZE
        if meth in ("isdigit", "isspace", "isalpha", "isalnum", "isupper", "islower", "tolower", "toupper"):
            return self.rt(meth, [narg(0, self.INT)]), self.INT
        if meth == "assert_fail":
            return self.rt("assert_fail", [narg(0, CP), narg(1, self.INT), narg(2, CP)]), self.VOID
        if meth == "qsort":
            base, _ = arg(0)
            compar, _ = arg(3)
            return self.rt("qsort", [base, narg(1, self.SIZE), narg(2, self.SIZE), compar]), self.VOID
        if meth == "bsearch":
            key, _ = arg(0)
            base, _ = arg(1)
            compar, _ = arg(4)
            return self.rt("bsearch", [key, base, narg(2, self.SIZE), narg(3, self.SIZE), compar]), VP
        if meth == "vprintf":
            fmt, _ = arg(0)
            ap, _ = arg(1)
            return self.rt("vprintf", [fmt, ap]), self.INT
        if meth == "vfprintf":
            stream, _ = arg(0)
            fmt, _ = arg(1)
            ap, _ = arg(2)
            return self.rt("vfprintf", [stream, fmt, ap]), self.INT
        if meth == "vsprintf":
            dst = narg(0, CP)
            fmt, _ = arg(1)
            ap, _ = arg(2)
            return self.rt("vsprintf", [dst, fmt, ap]), self.INT
        if meth == "vsnprintf":
            dst = narg(0, CP)
            n = narg(1, self.SIZE)
            fmt, _ = arg(2)
            ap, _ = arg(3)
            return self.rt("vsnprintf", [dst, n, fmt, ap]), self.INT
        if meth == "sscanf":
            src_s = narg(0, CP)
            fmt, _ = arg(1)
            rest = [self.gen_expr(a)[0] for a in args[2:]]
            return self.rt("sscanf", [src_s, fmt, *rest]), self.INT
        if meth == "fgets":
            return self.rt("fgets", [narg(0, CP), narg(1, self.INT), arg(2)[0]]), CP
        if meth == "fputs":
            if len(args) >= 2 and isinstance(args[0], c_ast.Constant) and args[0].type == "string":
                return self.rt("fputs_lit", [self.const(decode_string(args[0].value)), arg(1)[0]]), self.INT
            return self.rt("fputs", [narg(0, CP), arg(1)[0]]), self.INT
        if meth == "ungetc":
            return self.rt("ungetc", [narg(0, self.INT), arg(1)[0]]), self.INT
        if meth == "fflush":
            e, _ = arg(0)
            return self.rt("fflush", [e]), self.INT
        if meth == "fseek":
            return self.rt("fseek", [arg(0)[0], narg(1, self.LONG), narg(2, self.INT)]), self.INT
        if meth == "ftell":
            return self.rt("ftell", [arg(0)[0]]), self.LONG
        if meth == "rewind":
            return self.rt("rewind", [arg(0)[0]]), self.VOID
        if meth in ("feof", "ferror"):
            return self.rt(meth, [arg(0)[0]]), self.INT
        if meth == "clearerr":
            return self.rt("clearerr", [arg(0)[0]]), self.VOID
        if meth == "setvbuf":
            return self.rt("setvbuf", [arg(0)[0], arg(1)[0], narg(2, self.INT), narg(3, self.LONG)]), self.INT
        if meth == "setbuf":
            return self.rt("setbuf", [arg(0)[0], arg(1)[0]]), self.VOID
        if meth == "setlinebuf":
            return self.rt("setlinebuf", [arg(0)[0]]), self.VOID
        if meth == "perror":
            return self.rt("perror", [narg(0, CP)]), self.VOID
        if meth == "memchr":
            s_e, _ = arg(0)
            return self.rt("memchr", [s_e, narg(1, self.INT), narg(2, self.SIZE)]), VP
        if meth == "strrchr":
            return self.rt("strrchr", [narg(0, CP), narg(1, self.INT)]), CP
        if meth in ("strcspn", "strspn"):
            return self.rt(meth, [narg(0, CP), narg(1, CP)]), self.SIZE
        if meth == "strpbrk":
            return self.rt("strpbrk", [narg(0, CP), narg(1, CP)]), CP
        if meth == "strncat":
            return self.rt("strncat", [narg(0, CP), narg(1, CP), narg(2, self.SIZE)]), CP
        if meth == "strdup":
            return self.rt("strdup", [narg(0, CP), self.cline(node)]), CP
        if meth == "strerror":
            return self.rt("strerror", [narg(0, self.INT)]), CP
        if meth in ("strtol", "strtoul", "strtoll", "strtoull"):
            endp, _ = arg(1)
            ret_ty = {
                "strtol": self.LONG,
                "strtoul": self.ULONG,
                "strtoll": self.LLONG,
                "strtoull": self.ULLONG,
            }[meth]
            return self.rt(meth, [narg(0, CP), endp, narg(2, self.INT)]), ret_ty
        if meth == "strtod":
            endp, _ = arg(1)
            return self.rt("strtod", [narg(0, CP), endp]), self.DOUBLE
        if meth == "atol":
            return self.rt("atol", [narg(0, CP)]), self.LONG
        if meth == "atoll":
            return self.rt("atoll", [narg(0, CP)]), self.LLONG
        if meth == "atof":
            return self.rt("atof", [narg(0, CP)]), self.DOUBLE
        if meth == "cllabs":
            return self.rt("cllabs", [narg(0, self.LLONG)]), self.LLONG
        if meth == "getenv":
            return self.rt("getenv", [narg(0, CP)]), CP
        if meth in ("isxdigit", "ispunct", "isprint", "isgraph", "iscntrl", "isblank"):
            return self.rt(meth, [narg(0, self.INT)]), self.INT
        if meth == "errno_loc":
            return self.rt("errno_loc", []), self.pointer(self.INT)
        if meth == "va_start":
            lv = self.as_lvalue(args[0])
            return self.store(lv, self.rt("va_start", [self.nm("__cpy_va")])), self.VOID
        if meth == "va_copy":
            lv = self.as_lvalue(args[0])
            src_e, _ = arg(1)
            return self.store(lv, self.rt("va_copy", [src_e])), self.VOID
        if meth == "va_end":
            lv = self.as_lvalue(args[0])
            return self.store(lv, self.const(0)), self.VOID
        if meth == "va_arg":
            ap_e, _ = arg(0)
            tag = args[1]
            if not isinstance(tag, c_ast.Cast):
                self.err("va_arg requires a type", node)
            cast_ty = self.type_of(tag.to_type)
            if cast_ty.kind != "ptr" or cast_ty.pointee is None:
                self.err("va_arg internal type error", node)
            target_ty = self.resolve(cast_ty.pointee)
            val = self.rt("va_arg", [ap_e])
            if target_ty.kind == "int":
                val = self.convert(val, self.LLONG, target_ty, False, node)
            elif target_ty.kind == "float":
                if target_ty.bits == 32:
                    val = self._np32(val)
                else:
                    val = ast.Call(func=self.nm("float"), args=[val], keywords=[])
            return val, target_ty
        if meth in (
            "m_sqrt", "m_sin", "m_cos", "m_tan", "m_atan", "m_exp", "m_log",
            "m_fabs", "m_floor", "m_ceil", "m_asin", "m_acos", "m_sinh",
            "m_cosh", "m_tanh", "m_log10", "m_log2", "m_exp2", "m_cbrt",
            "m_round", "m_trunc",
        ):
            return self.rt(meth, [narg(0, self.DOUBLE)]), self.DOUBLE
        if meth in ("m_atan2", "m_pow", "m_fmod", "m_hypot", "m_fmin", "m_fmax"):
            return self.rt(meth, [narg(0, self.DOUBLE), narg(1, self.DOUBLE)]), self.DOUBLE
        if meth == "m_ldexp":
            return self.rt(meth, [narg(0, self.DOUBLE), narg(1, self.INT)]), self.DOUBLE
        if meth in ("m_modf", "m_frexp"):
            return self.rt(meth, [narg(0, self.DOUBLE), arg(1)[0]]), self.DOUBLE
        if meth in ("m_isnan", "m_isinf"):
            return self.rt(meth, [narg(0, self.DOUBLE)]), self.INT
        if meth == "longjmp":
            return self.rt("longjmp", [narg(0, VP), narg(1, self.INT)]), self.VOID
        if meth.startswith("lc_") and meth[3:] in LIBC_SIG:
            kinds, ret = LIBC_SIG[meth[3:]]
            K = {"i": self.INT, "u": self.UINT, "l": self.LONG, "z": self.SIZE, "p": VP, "s": CP,
                 "d": self.DOUBLE}
            out = []
            for i, k in enumerate(kinds):
                if k == "*":
                    out += [self.gen_expr(a)[0] for a in args[i:]]
                    break
                if i >= len(args):
                    break           # K&R-style short calls: the pass-through has defaults
                out.append(narg(i, K[k]))
            rty = {"v": self.VOID, **K}[ret]
            return self.rt(meth, out), rty
        self.err(f"builtin {meth} is not wired", node)
        raise AssertionError

    # -- statements ---------------------------------------------------------

    def gen_stmt(self, node: c_ast.Node) -> list[ast.stmt]:
        return self.apply_line(node, self._gen_stmt(node))

    def _gen_stmt(self, node: c_ast.Node) -> list[ast.stmt]:
        if self.simple_mode:
            return self._gen_stmt_simple(node)
        return self._gen_stmt_core(node)

    def _gen_stmt_simple(self, node: c_ast.Node) -> list[ast.stmt]:
        """Forward goto: skip with `_gt` until the label clears it. Compounds and
        labels stay visible so a jump can land; every other statement is gated.
        """
        if isinstance(node, c_ast.Compound):
            return self.gen_compound(node, fresh=True)
        if isinstance(node, c_ast.Label):
            lid = self._label_ids[node.name]
            g = self.simple_g
            assert g is not None
            clear = ast.If(
                test=ast.Compare(left=self.nm(g), ops=[ast.Eq()], comparators=[self.const(lid)]),
                body=[ast.Assign(targets=[self.nm(g, ast.Store())], value=self.const(0))],
                orelse=[],
            )
            return [clear] + self._gen_stmt_simple(node.stmt)
        if isinstance(node, c_ast.Goto):
            return [self._simple_goto(node)]
        inner = self._gen_stmt_core(node)
        if not inner:
            return []
        g = self.simple_g
        assert g is not None
        return [
            ast.If(
                test=ast.Compare(left=self.nm(g), ops=[ast.Eq()], comparators=[self.const(0)]),
                body=inner,
                orelse=[],
            )
        ]

    def _simple_goto(self, node: c_ast.Goto) -> ast.stmt:
        g = self.simple_g
        assert g is not None
        if node.name not in self._label_ids:
            self.err(f"undefined label '{node.name}'", node)
        lid = self._label_ids[node.name]
        body: list[ast.stmt] = [
            ast.Assign(targets=[self.nm(g, ast.Store())], value=self.const(lid))
        ]
        for run, labs in self.simple_sw:
            if lid not in labs:
                body.append(ast.Assign(targets=[self.nm(run, ast.Store())], value=self.const(False)))
        return ast.If(
            test=ast.Compare(left=self.nm(g), ops=[ast.Eq()], comparators=[self.const(0)]),
            body=body,
            orelse=[],
        )

    def _simple_exit_guard(self, loop: c_ast.Node, inner_flag: str | None = None) -> list[ast.stmt]:
        """Break a loop while a forward goto is aiming at a label outside it.

        Placed at the end of the body, before the C step, so `i`/`j` stay put.
        A label inside this loop is not a reason to break: the flag is cleared
        when that label is passed.
        """
        if not self.simple_mode or self.simple_g is None:
            return []
        g = self.simple_g
        names = self._loop_label_names.get(id(loop), ())
        ids = sorted(self._label_ids[n] for n in names if n in self._label_ids)
        nz = self.nm(g)
        if ids:
            test: ast.expr = ast.BoolOp(
                op=ast.And(),
                values=[
                    nz,
                    ast.UnaryOp(
                        op=ast.Not(),
                        operand=ast.Compare(
                            left=self.nm(g),
                            ops=[ast.In()],
                            comparators=[
                                ast.Tuple(elts=[self.const(i) for i in ids], ctx=ast.Load())
                            ],
                        ),
                    ),
                ],
            )
        else:
            test = nz
        if inner_flag is None:
            brk: list[ast.stmt] = [ast.Break()]
        else:
            brk = [
                ast.Assign(targets=[self.nm(inner_flag, ast.Store())], value=self.const(True)),
                ast.Break(),
            ]
        return [ast.If(test=test, body=brk, orelse=[])]

    def _gen_stmt_core(self, node: c_ast.Node) -> list[ast.stmt]:
        if isinstance(node, c_ast.Compound):
            return self.block_wrap(self.gen_compound(node, fresh=True))
        if isinstance(node, c_ast.Decl):
            return self.mark(node) + self.gen_decl(node)
        if isinstance(node, c_ast.If):
            return self.gen_if(node)
        if isinstance(node, c_ast.While):
            return self.gen_while(node)
        if isinstance(node, c_ast.DoWhile):
            return self.gen_do(node)
        if isinstance(node, c_ast.For):
            return self.gen_for(node)
        if isinstance(node, c_ast.Switch):
            return self.gen_switch(node)
        if isinstance(node, c_ast.Goto) or isinstance(node, c_ast.Label):
            self.err("goto is not in this milestone (M3)", node)
        if isinstance(node, c_ast.Return):
            return self.gen_return(node)
        if isinstance(node, c_ast.Break):
            return self.emit_jump("break", node)
        if isinstance(node, c_ast.Continue):
            return self.emit_jump("continue", node)
        if isinstance(node, c_ast.EmptyStatement):
            return
        if isinstance(node, c_ast.Pragma):
            self._handle_pragma(node)
            return []
        if isinstance(node, c_ast.Pragma):
            self._handle_pragma(node)
            return []
        if isinstance(node, c_ast.Pragma):
            self._handle_pragma(node)
            return []
        if isinstance(node, c_ast.Case) or isinstance(node, c_ast.Default):
            self.err("case label outside switch", node)
        if isinstance(node, c_ast.Assignment):
            return self.mark(node) + self.gen_assign_stmts(node)
        # expression statement
        e, _ = self.gen_expr(node)
        return self.mark(node) + [ast.Expr(value=e)]

    def block_wrap(self, stmts: list[ast.stmt]) -> list[ast.stmt]:
        # A compound used as a single statement is already a list; callers that
        # need one stmt (if/while body) use the list directly.
        return stmts

    def gen_compound(self, node: c_ast.Compound, fresh: bool) -> list[ast.stmt]:
        if fresh:
            self.push()
        stmts: list[ast.stmt] = []
        for it in node.block_items or []:
            stmts.extend(self.gen_stmt(it))
        if fresh:
            self.pop()
        return stmts

    def _widen(self, names: set[str]) -> None:
        for name in names:
            sym = self.scope.lookup(name)
            if sym is None or sym.py is None or sym.ty.kind != "int":
                continue
            self.range_bits[sym.py] = sym.ty.bits if sym.ty.signed else sym.ty.bits + 1
            if sym.ty.signed:
                self.nonneg.discard(sym.py)
            else:
                self.nonneg.add(sym.py)

    def _forget_ptrs(self, names: set[str]) -> None:
        """After a join, a pointer written on one path is no longer proven in range."""
        for name in names:
            sym = self.scope.lookup(name)
            if sym is None or sym.py is None:
                continue
            if sym.ty.kind in ("ptr", "arr"):
                self.ptr_ge0.discard(sym.py)

    @staticmethod
    def _is_setjmp_call(node: c_ast.Node) -> bool:
        return (isinstance(node, c_ast.FuncCall) and isinstance(node.name, c_ast.ID)
                and node.name.name in ("setjmp", "_setjmp", "__builtin_setjmp",
                                       "sigsetjmp", "__sigsetjmp"))

    def _find_setjmp(self, node: c_ast.Node | None) -> c_ast.FuncCall | None:
        if node is None:
            return None
        if self._is_setjmp_call(node):
            return node  # type: ignore[return-value]
        for _n, ch in node.children():
            hit = self._find_setjmp(ch)
            if hit is not None:
                return hit
        return None

    def _find_all_setjmp(self, node: c_ast.Node | None) -> list[c_ast.FuncCall]:
        out: list[c_ast.FuncCall] = []
        def walk(n: c_ast.Node | None) -> None:
            if n is None:
                return
            if self._is_setjmp_call(n):
                out.append(n)  # type: ignore[arg-type]
                return
            for _k, ch in n.children():
                walk(ch)
        walk(node)
        return out

    def gen_if_setjmp(self, node: c_ast.If, sj: c_ast.FuncCall) -> list[ast.stmt]:
        """if (... setjmp(jb) ...) A else B:
            _sjb = jb; _sjv = 0
            while True:
                try: if cond(_sjv): A else: B
                except LongJmp as e: if e.buf != _sjb: raise; _sjv = e.val or 1; continue
                break
        longjmp(jb, v) raises LongJmp(jb, v); the if is re-run with setjmp() == v.
        Values of locals are those at longjmp time (as if every local were volatile)."""
        for part in (node.iftrue, node.iffalse):
            br, co = self._body_flow(part)
            if (br or co) and self.loops:
                self.err("break/continue out of an if (setjmp(...)) is not supported", node)
        if not sj.args or not sj.args.exprs:
            self.err("setjmp needs a jmp_buf", sj)
        self._sj_i += 1
        vb, vv = f"_sjb{self._sj_i}", f"_sjv{self._sj_i}"
        self.used_py.update((vb, vv))
        jb, _ = self.gen_expr(sj.args.exprs[0])
        self._sj_subst[id(sj)] = vv
        try:
            inner = self.gen_if(node)
        finally:
            del self._sj_subst[id(sj)]
        E = ast.Name(id="_sje", ctx=ast.Load())
        handler = ast.ExceptHandler(
            type=ast.Attribute(value=self.nm("_rt"), attr="LongJmp", ctx=ast.Load()),
            name="_sje",
            body=[
                ast.If(test=ast.Compare(left=ast.Attribute(value=E, attr="buf", ctx=ast.Load()),
                                        ops=[ast.NotEq()], comparators=[self.nm(vb)]),
                       body=[ast.Raise()], orelse=[]),
                ast.Assign(targets=[ast.Name(id=vv, ctx=ast.Store())],
                           value=ast.BoolOp(op=ast.Or(), values=[
                               ast.Attribute(value=E, attr="val", ctx=ast.Load()), ast.Constant(1)])),
                ast.Continue(),
            ])
        loop = ast.While(test=ast.Constant(True), body=[
            ast.Try(body=inner, handlers=[handler], orelse=[], finalbody=[]),
            ast.Break()], orelse=[])
        return [ast.Assign(targets=[ast.Name(id=vb, ctx=ast.Store())], value=jb),
                ast.Assign(targets=[ast.Name(id=vv, ctx=ast.Store())], value=ast.Constant(0)),
                loop]

    def gen_if(self, node: c_ast.If) -> list[ast.stmt]:
        sj = self._find_setjmp(node.cond)
        if sj is not None and id(sj) not in self._sj_subst:
            return self.gen_if_setjmp(node, sj)
        ce, ct = self.gen_expr(node.cond)
        saved = set(self.ptr_ge0)
        body = self.as_body(node.iftrue)
        self.ptr_ge0 = set(saved)
        orelse = self.as_body(node.iffalse) if node.iffalse is not None else []
        targets = self._loop_targets(node.iftrue) | self._loop_targets(node.iffalse)
        self.ptr_ge0 = set(saved)
        self._forget_ptrs(targets)
        self._widen(targets)
        return self.mark(node) + [
            ast.If(test=self.as_bool(ce, ct), body=body, orelse=orelse)
        ]

    def as_body(self, node: c_ast.Node | None) -> list[ast.stmt]:
        if node is None:
            return [ast.Pass()]
        stmts = self.gen_stmt(node)
        return stmts or [ast.Pass()]

    def _body_flow(self, node: c_ast.Node | None) -> tuple[bool, bool]:
        """break/continue in this statement, not inside a nested loop.

        A switch does not swallow `continue`: that continues the enclosing
        loop. `break` inside the switch does not break the loop.
        """
        if node is None or isinstance(node, (c_ast.While, c_ast.DoWhile, c_ast.For)):
            return False, False
        if isinstance(node, c_ast.Switch):
            return False, self._switch_continues(node)
        br = isinstance(node, c_ast.Break)
        co = isinstance(node, c_ast.Continue)
        for _name, child in node.children():
            b2, c2 = self._body_flow(child)
            br = br or b2
            co = co or c2
        return br, co

    def _switch_continues(self, node: c_ast.Node) -> bool:
        if isinstance(node, (c_ast.While, c_ast.DoWhile, c_ast.For)):
            return False
        if isinstance(node, c_ast.Continue):
            return True
        for _, ch in node.children():
            if self._switch_continues(ch):
                return True
        return False

    def _not(self, test: ast.expr) -> ast.expr:
        return ast.UnaryOp(op=ast.Not(), operand=test)

    def _loop_targets(self, node: c_ast.Node | None) -> set[str]:
        acc: set[str] = set()
        if node is None:
            return acc
        if isinstance(node, c_ast.Assignment) and isinstance(node.lvalue, c_ast.ID):
            acc.add(node.lvalue.name)
        elif isinstance(node, c_ast.UnaryOp) and node.op in ("++", "--", "p++", "p--"):
            if isinstance(node.expr, c_ast.ID):
                acc.add(node.expr.name)
        elif isinstance(node, c_ast.Decl) and node.name:
            acc.add(node.name)
        for _, child in node.children():
            acc |= self._loop_targets(child)
        return acc

    def _saturate_loop(self, *nodes: c_ast.Node | None) -> None:
        """Loop-carried values are not a one-step range. Widen them to the type.

        A later assignment in the same iteration may tighten again (`x = y & 255`),
        and uses after that assignment see the tight range. The assignment's own
        RHS still sees the wide range, so `i = i + 1` keeps its overflow check.
        """
        names: set[str] = set()
        for node in nodes:
            names |= self._loop_targets(node)
        for name in names:
            sym = self.scope.lookup(name)
            if sym is None or sym.py is None:
                continue
            if sym.ty.kind in ("ptr", "arr"):
                self.ptr_ge0.discard(sym.py)
                continue
            if sym.ty.kind != "int":
                continue
            self.range_bits[sym.py] = sym.ty.bits if sym.ty.signed else sym.ty.bits + 1
            if sym.ty.signed:
                self.nonneg.discard(sym.py)
            else:
                self.nonneg.add(sym.py)

    def gen_while(self, node: c_ast.While) -> list[ast.stmt]:
        # C while continue rechecks the condition — same as Python while.
        self._saturate_loop(node.cond, node.stmt)
        self.loops.append("py")
        ce, ct = self.gen_expr(node.cond)
        test = self.as_bool(ce, ct)
        body = self.as_body(node.stmt)
        guard = self._simple_exit_guard(node)
        if guard:
            body = body + guard
        self.loops.pop()
        return [ast.While(test=test, body=body, orelse=[])]

    def gen_do(self, node: c_ast.DoWhile) -> list[ast.stmt]:
        self._saturate_loop(node.stmt, node.cond)
        _br, has_cont = self._body_flow(node.stmt)
        if not has_cont:
            self.loops.append("py")
            body = self.as_body(node.stmt)
            self.loops.pop()
            guard = self._simple_exit_guard(node)
            if guard:
                body = body + guard
            ce, ct = self.gen_expr(node.cond)
            test = self.as_bool(ce, ct)
            return [
                ast.While(
                    test=self.const(True),
                    body=body
                    + [
                        ast.If(test=self._not(test), body=[ast.Break()], orelse=[]),
                    ],
                    orelse=[],
                )
            ]
        flag = self.tmp()
        self.loops.append(("inner", flag))
        body = self.as_body(node.stmt)
        self.loops.pop()
        guard = self._simple_exit_guard(node, flag)
        if guard:
            body = body + guard
        ce, ct = self.gen_expr(node.cond)
        test = self.as_bool(ce, ct)
        inner = ast.While(test=self.const(True), body=body + [ast.Break()], orelse=[])
        outer = ast.While(
            test=self.const(True),
            body=[
                inner,
                ast.If(test=self.nm(flag), body=[ast.Break()], orelse=[]),
                ast.If(test=self._not(test), body=[ast.Break()], orelse=[]),
            ],
            orelse=[],
        )
        pre = ast.Assign(targets=[self.nm(flag, ast.Store())], value=self.const(False))
        return [pre, outer]

    def _try_const(self, node: c_ast.Node | None) -> int | None:
        if node is None:
            return None
        try:
            return self.const_eval(node)
        except CError:
            return None

    def _writes_c(self, node: c_ast.Node | None, name: str, dead: bool = False) -> bool:
        """True if `name` is assigned in node. A nested declaration of the same name shadows it."""
        if node is None or dead:
            return False
        if isinstance(node, c_ast.Compound):
            shadowed = False
            for it in node.block_items or []:
                if self._writes_c(it, name, shadowed):
                    return True
                if isinstance(it, c_ast.Decl) and it.name == name:
                    shadowed = True
            return False
        if isinstance(node, c_ast.For):
            init = node.init
            declared: list[str] = []
            if isinstance(init, c_ast.Decl) and init.name:
                declared = [init.name]
            elif isinstance(init, c_ast.DeclList):
                declared = [d.name for d in init.decls if isinstance(d, c_ast.Decl) and d.name]
            if name in declared:
                return False
            for _, ch in node.children():
                if self._writes_c(ch, name, False):
                    return True
            return False
        if isinstance(node, c_ast.Assignment) and isinstance(node.lvalue, c_ast.ID) and node.lvalue.name == name:
            return True
        if isinstance(node, c_ast.UnaryOp) and node.op in ("++", "--", "p++", "p--"):
            if isinstance(node.expr, c_ast.ID) and node.expr.name == name:
                return True
        for _, ch in node.children():
            if self._writes_c(ch, name, False):
                return True
        return False

    def _expr_stable(self, node: c_ast.Node | None, body: c_ast.Node | None, iv: str) -> bool:
        """Bound expression: constants and locals the body does not write and whose address is not taken."""
        if node is None:
            return False
        if isinstance(node, c_ast.Constant):
            return node.type != "string"
        if isinstance(node, c_ast.Cast):
            return self._expr_stable(node.expr, body, iv)
        if isinstance(node, c_ast.UnaryOp):
            if node.op not in ("+", "-", "~", "!"):
                return False
            return self._expr_stable(node.expr, body, iv)
        if isinstance(node, c_ast.BinaryOp):
            return self._expr_stable(node.left, body, iv) and self._expr_stable(node.right, body, iv)
        if isinstance(node, c_ast.ID):
            if node.name == iv:
                return False
            sym = self.scope.lookup(node.name)
            if sym is None:
                return False
            if sym.kind == "enum":
                return True
            if sym.kind not in ("local", "param", "static"):
                return False
            if node.name in self.escapes or sym.escaped:
                return False
            if self._writes_c(body, node.name):
                return False
            return True
        return False

    def _c_ge0(self, node: c_ast.Node | None) -> bool:
        if node is None:
            return False
        v = self._try_const(node)
        if v is not None:
            return v >= 0
        if isinstance(node, c_ast.ID):
            sym = self.scope.lookup(node.name)
            return bool(sym and sym.py and sym.py in self.nonneg)
        return False

    def _for_iv_init(self, init: c_ast.Node | None) -> tuple[str, c_ast.Node] | None:
        if isinstance(init, c_ast.Assignment) and init.op == "=" and isinstance(init.lvalue, c_ast.ID):
            if init.rvalue is None or isinstance(init.rvalue, c_ast.InitList):
                return None
            return init.lvalue.name, init.rvalue
        if isinstance(init, c_ast.Decl) and init.name and init.init is not None:
            if isinstance(init.init, c_ast.InitList):
                return None
            return init.name, init.init
        return None

    def _for_step(self, nxt: c_ast.Node | None, name: str) -> int | None:
        if isinstance(nxt, c_ast.UnaryOp) and isinstance(nxt.expr, c_ast.ID) and nxt.expr.name == name:
            if nxt.op in ("++", "p++"):
                return 1
            if nxt.op in ("--", "p--"):
                return -1
            return None
        if isinstance(nxt, c_ast.Assignment) and isinstance(nxt.lvalue, c_ast.ID) and nxt.lvalue.name == name:
            k = self._try_const(nxt.rvalue)
            if k is None or k <= 0:
                return None
            if nxt.op == "+=":
                return k
            if nxt.op == "-=":
                return -k
        return None

    def _at_type_edge(self, op: str, step: int, bound: c_ast.Node, ty: Ty) -> bool:
        """`i <= TYPE_MAX` (and the decreasing mirror) overflows in C. Leave it a while."""
        if not ty.signed:
            return False
        v = self._try_const(bound)
        if v is None:
            return False
        hi = (1 << (ty.bits - 1)) - 1
        lo = -(1 << (ty.bits - 1))
        if op == "<=" and step > 0 and v >= hi:
            return True
        if op == ">=" and step < 0 and v <= lo:
            return True
        return False

    def _mark_arr_bad(self, node: c_ast.Node | None) -> None:
        """Names used as a pointer (anything but the base of a[i]) cannot keep cell bounds."""
        if node is None:
            return
        if isinstance(node, c_ast.ArrayRef):
            if isinstance(node.name, c_ast.ID):
                self._mark_arr_bad(node.subscript)
            else:
                self._mark_arr_bad(node.name)
                self._mark_arr_bad(node.subscript)
            return
        if isinstance(node, c_ast.ID):
            self.arr_bad.add(node.name)
            return
        for _, ch in node.children():
            self._mark_arr_bad(ch)

    def _capture_loop_entry(self) -> None:
        sc: Scope | None = self.scope
        while sc is not None:
            for sym in sc.table.values():
                if sym.py is None or sym.ty.kind != "int" or sym.py in self.loop_entry:
                    continue
                bits = self.range_bits.get(sym.py)
                if bits is None or bits >= 62:
                    self.loop_entry[sym.py] = None
                else:
                    self.loop_entry[sym.py] = 1 << max(bits - 1, 0)
            sc = sc.parent

    def _trip_count(self, start: c_ast.Node, op: str, bound: c_ast.Node, step: int) -> int | None:
        a = self._try_const(start)
        b = self._try_const(bound)
        if a is None or b is None or step == 0:
            return None
        if step > 0 and op == "<":
            return 0 if a >= b else (b - a + step - 1) // step
        if step > 0 and op == "<=":
            return 0 if a > b else (b - a) // step + 1
        k = -step
        if step < 0 and op == ">":
            return 0 if a <= b else (a - b - 1) // k + 1
        if step < 0 and op == ">=":
            return 0 if a < b else (a - b) // k + 1
        return None

    def _c_abs(self, node: c_ast.Node | None) -> int | None:
        if node is None:
            return None
        v = self._try_const(node)
        if v is not None:
            return abs(v)
        if isinstance(node, c_ast.Cast) or (isinstance(node, c_ast.UnaryOp) and node.op in ("+", "-")):
            return self._c_abs(node.expr)
        if isinstance(node, c_ast.BinaryOp) and node.op == "&":
            for side in (node.left, node.right):
                c = self._try_const(side)
                if c is not None and c >= 0:
                    return c
        if isinstance(node, c_ast.ArrayRef) and isinstance(node.name, c_ast.ID):
            sym = self.scope.lookup(node.name.name)
            if sym is not None and sym.py is not None and sym.py in self.cell_abs:
                cap = self.cell_abs[sym.py]
                if cap is not None:
                    return cap
        return None

    def _account(self, node: c_ast.Node | None) -> tuple[dict[str, int], set[str]]:
        """Per execution: abs added to each name, and names written in a way we cannot bound."""
        acc: dict[str, int] = {}
        poison: set[str] = set()
        if node is None:
            return acc, poison
        if isinstance(node, c_ast.Compound):
            for it in node.block_items or []:
                d, p = self._account(it)
                poison |= p
                for name, delta in d.items():
                    if name not in poison:
                        acc[name] = acc.get(name, 0) + delta
            return {k: v for k, v in acc.items() if k not in poison}, poison
        if isinstance(node, c_ast.If):
            d1, p1 = self._account(node.iftrue)
            d2, p2 = self._account(node.iffalse)
            poison |= p1 | p2
            for name in set(d1) | set(d2):
                if name in poison:
                    continue
                acc[name] = max(d1.get(name, 0), d2.get(name, 0))
            return acc, poison
        if isinstance(node, (c_ast.While, c_ast.DoWhile, c_ast.Switch)):
            return {}, set(self._loop_targets(node))
        if isinstance(node, c_ast.For):
            parsed = self._for_iv_init(node.init)
            step = self._for_step(node.next, parsed[0]) if parsed else None
            cond = node.cond
            trips: int | None = None
            iv = None
            if (
                parsed
                and step
                and isinstance(cond, c_ast.BinaryOp)
                and isinstance(cond.left, c_ast.ID)
                and cond.left.name == parsed[0]
                and cond.op in ("<", "<=", ">", ">=")
                and ((step > 0 and cond.op in ("<", "<=")) or (step < 0 and cond.op in (">", ">=")))
                and self._expr_stable(cond.right, node.stmt, parsed[0])
                and not self._writes_c(node.stmt, parsed[0])
            ):
                iv = parsed[0]
                trips = self._trip_count(parsed[1], cond.op, cond.right, step)
            if iv is None or trips is None:
                return {}, set(self._loop_targets(node))
            d, p = self._account(node.stmt)
            poison |= p
            poison.add(iv)
            for name, delta in d.items():
                if name not in poison:
                    acc[name] = delta * trips
            return acc, poison
        if isinstance(node, c_ast.Assignment) and isinstance(node.lvalue, c_ast.ID):
            name = node.lvalue.name
            if node.op in ("+=", "-="):
                d = self._c_abs(node.rvalue)
                if d is None:
                    poison.add(name)
                else:
                    acc[name] = d
            else:
                poison.add(name)
            return acc, poison
        if isinstance(node, c_ast.UnaryOp) and node.op in ("++", "--", "p++", "p--"):
            if isinstance(node.expr, c_ast.ID):
                poison.add(node.expr.name)
            return acc, poison
        if isinstance(node, c_ast.Decl) and node.name:
            poison.add(node.name)
            return acc, poison
        # Expression statement or other wrapper: look through one level, but do not
        # re-count an assignment we already handled.
        for _, ch in node.children():
            d, p = self._account(ch)
            poison |= p
            for name, delta in d.items():
                if name not in poison:
                    acc[name] = acc.get(name, 0) + delta
        return {k: v for k, v in acc.items() if k not in poison}, poison

    def _prove_accums(self, body: c_ast.Node | None) -> None:
        """If a range nest adds a bounded amount, the accumulator stays inside its type."""
        prod = 1
        for t in self.range_trips:
            if t is None:
                return
            prod *= t
        deltas, poison = self._account(body)
        for name, delta in deltas.items():
            if name in poison:
                continue
            sym = self.scope.lookup(name)
            if sym is None or sym.py is None or sym.ty.kind != "int" or not sym.ty.signed:
                continue
            entry = self.loop_entry.get(sym.py)
            if entry is None:
                continue
            final = entry + prod * delta
            hi = (1 << (sym.ty.bits - 1)) - 1
            if final <= hi:
                self.proven_abs[sym.py] = final

    def _gen_range_for(self, node: c_ast.For) -> list[ast.stmt] | None:
        """Canonical `for (i = A; i < B; i++)` as `for i in range`, or None to keep while.

        After a condition exit, C's `i` is the first value that failed the test
        (Python's for leaves the last yielded value). An empty range must leave
        `i == A`, so the fixing assignment sits in for-else and only runs when
        the range was non-empty and did not break.
        """
        parsed = self._for_iv_init(node.init)
        if parsed is None or node.cond is None or not isinstance(node.cond, c_ast.BinaryOp):
            return None
        name, rhs = parsed
        cond = node.cond
        if cond.op not in ("<", "<=", ">", ">=") or not isinstance(cond.left, c_ast.ID) or cond.left.name != name:
            return None
        step = self._for_step(node.next, name)
        if step is None:
            return None
        if step > 0 and cond.op not in ("<", "<="):
            return None
        if step < 0 and cond.op not in (">", ">="):
            return None
        sym = self.scope.lookup(name)
        if sym is None or sym.py is None or sym.kind not in ("local", "param", "static"):
            return None
        ty = self.resolve(sym.ty)
        if not self._is_int(ty):
            return None
        if name in self.escapes or sym.escaped or self._writes_c(node.stmt, name):
            return None
        if not self._expr_stable(cond.right, node.stmt, name):
            return None
        if self._at_type_edge(cond.op, step, cond.right, ty):
            return None
        py = sym.py
        be, bt = self.gen_expr(cond.right)
        setup: list[ast.stmt] = []
        if not self._simple(be):
            tname = self.tmp()
            setup.append(ast.Assign(targets=[self.nm(tname, ast.Store())], value=be))
            be = self.nm(tname)
        if cond.op == "<":
            stop: ast.expr = be
        elif cond.op == "<=":
            stop = ast.BinOp(left=be, op=ast.Add(), right=self.const(1))
        elif cond.op == ">":
            stop = be
        else:
            stop = ast.BinOp(left=be, op=ast.Sub(), right=self.const(1))
        if step > 0:
            lower_ok = self._c_ge0(rhs)
        elif cond.op == ">=":
            lower_ok = self._c_ge0(cond.right)
        else:
            bv = self._try_const(cond.right)
            lower_ok = (bv is not None and bv >= -1) or (bv is None and self._c_ge0(cond.right))
        trips = self._trip_count(rhs, cond.op, cond.right, step)
        outermost = not self.range_trips
        if outermost:
            self._capture_loop_entry()
        self.range_trips.append(trips)
        self._saturate_loop(node.stmt)
        if lower_ok:
            self.nonneg.add(py)
        else:
            self.nonneg.discard(py)
        self._prove_accums(node.stmt)
        self.loops.append("py")
        body = self.as_body(node.stmt)
        self.loops.pop()
        guard = self._simple_exit_guard(node)
        if guard:
            body = body + guard
        self.range_trips.pop()
        if outermost:
            self.loop_entry.clear()
        if ty.signed:
            self.nonneg.discard(py)
        else:
            self.nonneg.add(py)
        self.range_bits[py] = ty.bits if ty.signed else ty.bits + 1
        self.fit_bits[py] = ty.bits
        start_c = self._try_const(rhs)
        stop_c = self._const_int(stop)
        if (
            start_c is not None
            and stop_c is not None
            and ((step > 0 and start_c < stop_c) or (step < 0 and start_c > stop_c))
        ):
            if step == 1 and start_c == 0:
                args = [self.const(stop_c)]
            elif step == 1:
                args = [self.const(start_c), self.const(stop_c)]
            else:
                args = [self.const(start_c), self.const(stop_c), self.const(step)]
            loop = ast.For(
                target=self.nm(py, ast.Store()),
                iter=ast.Call(func=self.nm("range"), args=args, keywords=[]),
                body=body,
                orelse=[
                    ast.Assign(
                        targets=[self.nm(py, ast.Store())],
                        value=ast.BinOp(left=self.nm(py), op=ast.Add(), right=self.const(step)),
                    )
                ],
            )
            return setup + [loop]
        ae, be2, cty = self.uac(self.nm(py), ty, be, bt)
        test = self.as_bool(self.apply_bin(cond.op, ae, be2, cty), self.INT)
        args = [self.nm(py), stop] if step == 1 else [self.nm(py), stop, self.const(step)]
        loop = ast.For(
            target=self.nm(py, ast.Store()),
            iter=ast.Call(func=self.nm("range"), args=args, keywords=[]),
            body=body,
            orelse=[
                ast.Assign(
                    targets=[self.nm(py, ast.Store())],
                    value=ast.BinOp(left=self.nm(py), op=ast.Add(), right=self.const(step)),
                )
            ],
        )
        return setup + [ast.If(test=test, body=[loop], orelse=[])]

    def gen_for(self, node: c_ast.For) -> list[ast.stmt]:
        pre: list[ast.stmt] = []
        self.push()
        if node.init is not None:
            if isinstance(node.init, c_ast.DeclList):
                for d in node.init.decls:
                    pre.extend(self.gen_decl(d))
            elif isinstance(node.init, c_ast.Decl):
                pre.extend(self.gen_decl(node.init))
            else:
                e, _ = self.gen_expr(node.init)
                pre.append(ast.Expr(value=e))
        ranged = self._gen_range_for(node)
        if ranged is not None:
            self.pop()
            # If _gen_range_for folded a constant start into range(...) directly, drop the redundant pre-init.
            if (
                len(pre) == 1
                and isinstance(pre[0], ast.Expr)
                and isinstance(pre[0].value, ast.NamedExpr)
                and isinstance(ranged[-1], ast.For)
                and isinstance(ranged[-1].target, ast.Name)
                and pre[0].value.target.id == ranged[-1].target.id
            ):
                return ranged
            return pre + ranged
        # Init ran once. Everything the condition, body, or step writes is loop-carried.
        self._saturate_loop(node.cond, node.next, node.stmt)
        if node.cond is not None:
            ce, ct = self.gen_expr(node.cond)
            test: ast.expr = self.as_bool(ce, ct)
        else:
            test = self.const(True)
        _br, has_cont = self._body_flow(node.stmt)
        if not has_cont:
            self.loops.append("py")
            body = self.as_body(node.stmt)
            self.loops.pop()
            guard = self._simple_exit_guard(node)
            if guard:
                body = body + guard
            nxt: list[ast.stmt] = []
            if node.next is not None:
                e, _ = self.gen_expr(node.next)
                nxt.append(ast.Expr(value=e))
            self.pop()
            return pre + [ast.While(test=test, body=body + nxt, orelse=[])]
        # continue must run the step, so the step is outside the inner loop.
        # Generate the body first so ranges follow one iteration's order.
        flag = self.tmp()
        self.loops.append(("inner", flag))
        body = self.as_body(node.stmt)
        self.loops.pop()
        guard = self._simple_exit_guard(node, flag)
        if guard:
            body = body + guard
        nxt = []
        if node.next is not None:
            e, _ = self.gen_expr(node.next)
            nxt.append(ast.Expr(value=e))
        self.pop()
        inner = ast.While(test=self.const(True), body=body + [ast.Break()], orelse=[])
        outer = ast.While(
            test=self.const(True),
            body=[
                ast.If(test=self._not(test), body=[ast.Break()], orelse=[]),
                inner,
                ast.If(test=self.nm(flag), body=[ast.Break()], orelse=[]),
                *nxt,
            ],
            orelse=[],
        )
        pre.append(ast.Assign(targets=[self.nm(flag, ast.Store())], value=self.const(False)))
        return pre + [outer]

    def _case_in_loop(self, node: c_ast.Node | None, in_loop: bool) -> None:
        if node is None:
            return
        if isinstance(node, (c_ast.While, c_ast.DoWhile, c_ast.For)):
            in_loop = True
        if in_loop and isinstance(node, (c_ast.Case, c_ast.Default)):
            self.err("case label inside a loop", node)
        for _, ch in node.children():
            self._case_in_loop(ch, in_loop)

    def gen_switch(self, node: c_ast.Switch) -> list[ast.stmt]:
        # `continue` must reach the enclosing loop, so the switch is not a
        # Python loop. `break` clears a run flag; each following statement is
        # its own `if run` so the rest of the case is skipped.
        self._case_in_loop(node.stmt, False)
        ce, ct = self.gen_expr(node.cond)
        ce, ct = self.promote(ce, ct)
        if ct.kind != "int":
            self.err("switch quantity is not an integer", node)
        if not ct.signed:
            ce = self.mask_n(ce, ct.bits)
        cond = self.tmp()
        run = self.tmp()
        labels: list[int] = []

        def case_bits(lab: int) -> int:
            if ct.signed:
                return lab
            return lab & ((1 << ct.bits) - 1)

        def walk_labels(n: c_ast.Node) -> None:
            if isinstance(n, c_ast.Case):
                labels.append(case_bits(self.const_eval(n.expr)))
                for s in n.stmts or []:
                    walk_labels(s)
            elif isinstance(n, (c_ast.Default, c_ast.Compound)):
                kids = n.stmts if isinstance(n, c_ast.Default) else (n.block_items or [])
                for s in kids or []:
                    walk_labels(s)

        walk_labels(node.stmt)
        pre = [
            ast.Assign(targets=[self.nm(cond, ast.Store())], value=ce),
            ast.Assign(targets=[self.nm(run, ast.Store())], value=self.const(False)),
        ]
        matched: str | None = None
        if labels:
            cmp: ast.expr | None = None
            for lab in labels:
                one = ast.Compare(left=self.nm(cond), ops=[ast.Eq()], comparators=[self.const(lab)])
                cmp = one if cmp is None else ast.BoolOp(op=ast.Or(), values=[cmp, one])
            matched = self.tmp()
            pre.append(ast.Assign(targets=[self.nm(matched, ast.Store())], value=cmp))
        body: list[ast.stmt] = []
        self.loops.append(("switch", run))
        if self.simple_mode and self.simple_g is not None:
            names = self._sw_label_names.get(id(node), ())
            self.simple_sw.append((run, {self._label_ids[n] for n in names if n in self._label_ids}))

        def emit(n: c_ast.Node) -> None:
            if isinstance(n, c_ast.Compound):
                self.push()
                for it in n.block_items or []:
                    emit(it)
                self.pop()
                return
            if isinstance(n, c_ast.Case):
                body.append(
                    ast.If(
                        test=ast.Compare(
                            left=self.nm(cond),
                            ops=[ast.Eq()],
                            comparators=[self.const(case_bits(self.const_eval(n.expr)))],
                        ),
                        body=[ast.Assign(targets=[self.nm(run, ast.Store())], value=self.const(True))],
                        orelse=[],
                    )
                )
                for s in n.stmts or []:
                    emit(s)
                return
            if isinstance(n, c_ast.Default):
                test: ast.expr = (
                    ast.UnaryOp(op=ast.Not(), operand=self.nm(matched)) if matched else self.const(True)
                )
                body.append(
                    ast.If(
                        test=test,
                        body=[ast.Assign(targets=[self.nm(run, ast.Store())], value=self.const(True))],
                        orelse=[],
                    )
                )
                for s in n.stmts or []:
                    emit(s)
                return
            if isinstance(n, c_ast.Break):
                stop = ast.Assign(targets=[self.nm(run, ast.Store())], value=self.const(False))
                if self.simple_mode and self.simple_g is not None:
                    stop = ast.If(
                        test=ast.Compare(
                            left=self.nm(self.simple_g),
                            ops=[ast.Eq()],
                            comparators=[self.const(0)],
                        ),
                        body=[stop],
                        orelse=[],
                    )
                body.append(stop)
                return
            for s in self.gen_stmt(n):
                body.append(ast.If(test=self.nm(run), body=[s], orelse=[]))

        if isinstance(node.stmt, c_ast.Compound):
            self.push()
            for it in node.stmt.block_items or []:
                emit(it)
            self.pop()
        else:
            emit(node.stmt)
        self.loops.pop()
        if self.simple_mode and self.simple_g is not None:
            self.simple_sw.pop()
        return self.mark(node) + pre + (body or [ast.Pass()])

    def emit_jump(self, kind: str, node: object) -> list[ast.stmt]:
        if not self.loops:
            self.err(f"{kind} outside loop", node)
        for i in range(len(self.loops) - 1, -1, -1):
            top = self.loops[i]
            if isinstance(top, tuple) and top[0] == "switch":
                if kind == "break":
                    return [ast.Assign(targets=[self.nm(top[1], ast.Store())], value=self.const(False))]
                continue
            if top == "py":
                return [ast.Break() if kind == "break" else ast.Continue()]
            if isinstance(top, tuple) and top[0] == "inner":
                if kind == "continue":
                    return [ast.Break()]
                flag = top[1]
                return [
                    ast.Assign(targets=[self.nm(flag, ast.Store())], value=self.const(True)),
                    ast.Break(),
                ]
        self.err(f"{kind} outside loop", node)
        return []

    def enter_loop(self) -> int:
        self.loop_i += 1
        self.loops.append(self.loop_i)
        return self.loop_i

    def flow(self, kind: str, node: object) -> ast.stmt:
        if not self.loops:
            self.err(f"{kind} outside loop", node)
        lid = self.loops[-1]
        return ast.Raise(
            exc=ast.Call(
                func=ast.Attribute(value=self.nm("_rt"), attr="Flow", ctx=ast.Load()),
                args=[self.const(kind), self.const(lid)],
                keywords=[],
            ),
            cause=None,
        )

    def flow_try(self, lid: int, body: list[ast.stmt]) -> ast.stmt:
        # except Flow as _fl: if target mismatch: raise; if break: break
        fl = "_fl"
        handler = ast.ExceptHandler(
            type=ast.Attribute(value=self.nm("_rt"), attr="Flow", ctx=ast.Load()),
            name=fl,
            body=[
                ast.If(
                    test=ast.Compare(
                        left=ast.Attribute(value=self.nm(fl), attr="target", ctx=ast.Load()),
                        ops=[ast.NotEq()],
                        comparators=[self.const(lid)],
                    ),
                    body=[ast.Raise(exc=None, cause=None)],
                    orelse=[],
                ),
                ast.If(
                    test=ast.Compare(
                        left=ast.Attribute(value=self.nm(fl), attr="kind", ctx=ast.Load()),
                        ops=[ast.Eq()],
                        comparators=[self.const("break")],
                    ),
                    body=[ast.Break()],
                    orelse=[],
                ),
            ],
        )
        return ast.Try(body=body or [ast.Pass()], handlers=[handler], orelse=[], finalbody=[])

    def gen_return(self, node: c_ast.Return) -> list[ast.stmt]:
        assert self.func_ret is not None
        if node.expr is None:
            if self.func_ret.kind == "float":
                return self.mark(node) + [ast.Return(value=self._float_zero(self.func_ret))]
            if self.func_ret.kind != "void":
                return self.mark(node) + [ast.Return(value=self.const(0))]
            return self.mark(node) + [ast.Return(value=None)]
        if self.func_ret.kind == "void":
            e, _ = self.gen_expr(node.expr)
            return self.mark(node) + [ast.Expr(value=e), ast.Return(value=None)]
        if self._is_agg(self.func_ret):
            e, t = self.gen_expr(node.expr)
            if not self._is_agg(t):
                self.err("return of non-structure from a structure function", node)
            n = self.sizeof(self.func_ret)
            dest = self.tmp()
            return self.mark(node) + [
                ast.Assign(
                    targets=[self.nm(dest, ast.Store())],
                    value=self.rt("arr", [self.const(n), self.const("B")]),
                ),
                ast.Expr(value=self.rt("memcpy", [self.nm(dest), e, self.const(n)])),
                ast.Return(value=self.nm(dest)),
            ]
        e, t = self.gen_expr(node.expr)
        v = self.convert(e, t, self.func_ret, False, node)
        v = self.finish_store(self.func_ret, v) if self.func_ret.kind == "int" else v
        return self.mark(node) + [ast.Return(value=v)]

    # -- declarations -------------------------------------------------------

    def gen_decl(self, decl: c_ast.Decl) -> list[ast.stmt]:
        if isinstance(decl.type, c_ast.FuncDecl):
            return []
        storage = set(decl.storage or [])
        if "typedef" in storage:
            self.typedefs[decl.name] = self.type_of(decl.type)
            return []
        ty = self._finish_array(self.type_of(decl.type), decl.init)
        name = decl.name
        if name is None:
            return []
        if self.scope.here(name) is not None:
            self.err(f"redefinition of '{name}'", decl)
        static = "static" in storage and self.func is not None
        if static:
            py = self.fresh(f"{self.func}_{name}")
            sym = Sym(name, py, ty, "static", escaped=name in self.escapes and ty.kind in ("int", "float", "ptr"))
            self.scope.define_new(name, sym) if False else self.scope.table.__setitem__(name, sym)
            self.emit_static(sym, decl)
            return []
        escaped = name in self.escapes and ty.kind in ("int", "float", "ptr")
        py = self.fresh(name)
        sym = Sym(name, py, ty, "local", escaped=escaped)
        self.scope.table[name] = sym
        return self.emit_local(sym, decl)

    def emit_static(self, sym: Sym, decl: c_ast.Decl) -> None:
        # Initialized once, at module level.
        self.inits.extend(self.init_stmts(sym, decl, static=True))

    def emit_local(self, sym: Sym, decl: c_ast.Decl) -> list[ast.stmt]:
        return self.init_stmts(sym, decl, static=False)

    def init_stmts(self, sym: Sym, decl: c_ast.Decl, static: bool) -> list[ast.stmt]:
        ty = self.resolve(sym.ty)
        py = sym.py
        stmts: list[ast.stmt] = []
        if ty.kind == "arr" and ty.length is None and ty.dim is not None:
            n_e, n_t = self.gen_expr(ty.dim)  # type: ignore[arg-type]
            n_e = self.index_expr(n_e, n_t)
            stmts.append(
                ast.Assign(
                    targets=[self.nm(py, ast.Store())],
                    value=self.rt("arr", [n_e, self.const(self.fmt(ty.pointee))]),  # type: ignore[arg-type]
                )
            )
            self.ptr_ge0.add(py)
            if static or sym.kind == "global":
                self.globals_assigned.add(py)
            return stmts
        if ty.kind == "arr" or self._is_agg(ty):
            if ty.kind == "arr" and ty.length is None:
                self.err(f"array '{sym.name}' has unknown size", decl)
            how, count, fmt = self._storage(ty)
            stmts.append(
                ast.Assign(
                    targets=[self.nm(py, ast.Store())],
                    value=self.rt("arr", [self.const(count), self.const(fmt)]),
                )
            )
            self.ptr_ge0.add(py)
            if ty.kind == "arr" and fmt in ("b", "h", "i", "q") and sym.name not in self.arr_bad:
                self.cell_abs[py] = 0
            if decl.init is not None:
                stmts.extend(self._init_into(self.nm(py), ty, decl.init, how == "flat", decl))
            if static or sym.kind == "global":
                self.globals_assigned.add(py)
            return stmts
        if ty.kind == "func":
            return []
        if sym.escaped and ty.kind == "float":
            init_v: ast.expr = self._float_zero(ty)
            if decl.init is not None:
                e, t = self.gen_expr(decl.init)
                init_v = self.convert(e, t, ty, False, decl)
            stmts.append(
                ast.Assign(
                    targets=[self.nm(py, ast.Store())],
                    value=self.rt("slot", [self.const(self.fmt(ty)), init_v]),
                )
            )
            return stmts
        if sym.escaped and ty.kind in ("int", "ptr"):
            init_v = self.const(0)
            if decl.init is not None:
                e, t = self.gen_expr(decl.init)
                init_v = self.finish_store(ty, self.convert(e, t, ty, False, decl))
            stmts.append(
                ast.Assign(
                    targets=[self.nm(py, ast.Store())],
                    value=self.rt("slot", [self.const(self.fmt(ty)), init_v]),
                )
            )
            return stmts
        if decl.init is not None:
            if isinstance(decl.init, c_ast.InitList):
                self.err("aggregate initializer for a scalar", decl)
            if isinstance(decl.init, c_ast.Constant) and decl.init.type == "string" and ty.kind == "ptr":
                data = decode_string(decl.init.value) + b"\x00"
                value: ast.expr = self._intern_str(data)
            else:
                e, t = self.gen_expr(decl.init)
                value = self.convert(e, t, ty, False, decl)
                value = self.finish_store(ty, value) if ty.kind == "int" else value
        else:
            value = self._float_zero(ty) if ty.kind == "float" else self.const(0)
        if sym.kind in ("global", "static"):
            self.globals_assigned.add(py)
        if ty.kind == "int":
            self.note_stored(py, ty, value)
        elif ty.kind == "ptr":
            self._note_ptr(py, value)
        stmts.append(ast.Assign(targets=[self.nm(py, ast.Store())], value=value))
        return stmts

    # -- top level ----------------------------------------------------------

    def build(self, tree: c_ast.FileAST) -> ast.Module:
        for ext in tree.ext or []:
            if isinstance(ext, (c_ast.FuncDef, c_ast.Decl)):
                _walk_addr(ext, self.escapes)
        # Typedefs, tags and every global / prototype in source order, before
        # bodies: a typedef that lays out an aggregate by value sees the tags
        # defined above it, and calls and escapes see a complete symbol table.
        for ext in tree.ext or []:
            if isinstance(ext, c_ast.Pragma):
                self._handle_pragma(ext)
            elif isinstance(ext, c_ast.Typedef):
                self.typedefs[ext.name] = self.type_of(ext.type)
            elif isinstance(ext, c_ast.Decl):
                self.register_global(ext)
            elif isinstance(ext, c_ast.FuncDef):
                self.register_func(ext)
        self._pack = 0
        self._pack_stack.clear()
        for ext in tree.ext or []:
            if isinstance(ext, c_ast.FuncDef):
                self.emit_func(ext)
            elif isinstance(ext, c_ast.Decl):
                self.emit_global(ext)
            elif isinstance(ext, (c_ast.Typedef,)):
                continue
            elif isinstance(ext, c_ast.Pragma):
                self._handle_pragma(ext)
                continue
            elif not isinstance(ext, (c_ast.Decl, c_ast.FuncDef, c_ast.Typedef)):
                # already registered; ignore empty
                if not isinstance(ext, (c_ast.Decl, c_ast.FuncDef)):
                    pass
        for _fn in self.funcs_ast:
            if isinstance(_fn, ast.FunctionDef):
                self._trim_dead_for_else(_fn)
        str_stmts: list[ast.stmt] = [
            ast.Assign(
                targets=[self.nm(name, ast.Store())],
                value=self.rt("cstr", [self.const(blob)]),
            )
            for blob, name in self._str_pool.items()
        ]
        fmt_stmts: list[ast.stmt] = [
            ast.Assign(
                targets=[self.nm(name, ast.Store())],
                value=self._ast_parsed_fmt(parsed),
            )
            for name, parsed in self._fmt_pool.values()
        ]
        rest = str_stmts + fmt_stmts + self.funcs_ast + self._preamble_ftab() + self.inits
        used_names: set[str] = set()
        for _st in rest:
            for _n in ast.walk(_st):
                if isinstance(_n, ast.Name) and isinstance(_n.ctx, ast.Load):
                    used_names.add(_n.id)
        lmap_stmts = [self._preamble_lmap()] if (self.asan or self.trap) else []
        body = self._preamble_rt(used_names) + self._preamble_float(used_names) + lmap_stmts + rest
        if self.main_py is not None:
            body.append(self._preamble_entry())
        if not self.funcs_ast and not self.inits:
            body.append(ast.Pass())
        mod = ast.Module(body=body, type_ignores=[])
        ast.fix_missing_locations(mod)
        return mod

    @staticmethod
    def _trim_dead_for_else(fn: ast.FunctionDef) -> None:
        """Drop `else: iv = iv + step` on `for iv in range(...)` when `iv` is definitely dead afterwards."""
        def _is_range_else(st: ast.stmt) -> str | None:
            if (
                isinstance(st, ast.For)
                and isinstance(st.target, ast.Name)
                and len(st.orelse) == 1
                and isinstance(st.orelse[0], ast.Assign)
                and len(st.orelse[0].targets) == 1
                and isinstance(st.orelse[0].targets[0], ast.Name)
                and st.orelse[0].targets[0].id == st.target.id
            ):
                return st.target.id
            return None

        def _may_read_before_write(stmts: list[ast.stmt], var: str) -> bool:
            for s in stmts:
                # Plain overwrite `var = expr` where rhs does not read var kills var
                if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name) and s.targets[0].id == var:
                    if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id == var for n in ast.walk(s.value)):
                        return True
                    return False
                # `for var in range(...)` where iter doesn't read var kills var
                if isinstance(s, ast.For) and isinstance(s.target, ast.Name) and s.target.id == var:
                    if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id == var for n in ast.walk(s.iter)):
                        return True
                    return False
                if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id == var for n in ast.walk(s)):
                    return True
            return False

        def _walk_block(stmts: list[ast.stmt], outer_tail: list[ast.stmt], in_loop: bool) -> None:
            for i, s in enumerate(stmts):
                tail = stmts[i + 1:] + outer_tail
                iv = _is_range_else(s)
                if iv is not None:
                    if not in_loop:
                        if not _may_read_before_write(tail, iv):
                            s.orelse = []
                    else:
                        if not _may_read_before_write(tail, iv) and not _may_read_before_write(stmts[:i], iv):
                            s.orelse = []
                child_in_loop = in_loop or isinstance(s, (ast.For, ast.While))
                child_tail = tail if not isinstance(s, (ast.For, ast.While)) else (stmts[i:] + outer_tail)
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(s, attr, None)
                    if isinstance(sub, list) and sub:
                        _walk_block(sub, child_tail, child_in_loop)

        _walk_block(fn.body, [], False)

    def _preamble_rt(self, used_names: set[str] | None = None) -> list[ast.stmt]:
        """Bind _rt from the process cache, or install a fresh one.

        `python3 out.py` has no injected runtime. `cpyast --run` puts one in
        sys.modules before exec, so this does not build a second.
        """
        get_rt = ast.Assign(
            targets=[self.nm("_rt", ast.Store())],
            value=ast.Call(
                func=ast.Attribute(
                    value=ast.Attribute(value=self.nm("_sys"), attr="modules", ctx=ast.Load()),
                    attr="get",
                    ctx=ast.Load(),
                ),
                args=[self.const("cpyast_rt")],
                keywords=[],
            ),
        )
        install = ast.If(
            test=ast.Compare(left=self.nm("_rt"), ops=[ast.Is()], comparators=[self.const(None)]),
            body=[
                ast.ImportFrom(
                    module="cpyast.rt",
                    names=[ast.alias(name="install", asname="_install")],
                    level=0,
                ),
                ast.Assign(
                    targets=[self.nm("_rt", ast.Store())],
                    value=ast.Call(func=self.nm("_install"), args=[], keywords=[]),
                ),
            ],
            orelse=[],
        )
        got = [
            ast.Import(names=[ast.alias(name="sys", asname="_sys")]),
            get_rt,
            install,
        ]
        if self.trap:
            got.append(
                ast.Assign(
                    targets=[
                        ast.Attribute(value=self.nm("_rt"), attr="trap", ctx=ast.Store())
                    ],
                    value=self.const(True),
                )
            )
        if not self.asan:
            got.append(
                ast.Assign(
                    targets=[
                        ast.Attribute(value=self.nm("_rt"), attr="asan", ctx=ast.Store())
                    ],
                    value=self.const(False),
                )
            )
        if self.line_buffered:
            got.append(ast.Expr(value=self.rt("set_line_buffered", [self.const(True)])))
        mem_names = [
            "_rb", "_wb", "_rB", "_wB", "_rh", "_wh", "_rH", "_wH",
            "_ri", "_wi", "_rI", "_wI", "_rq", "_wq", "_rQ", "_wQ",
            "_rf", "_wf", "_rF", "_wF",
        ]
        if used_names is None or any(n in used_names for n in mem_names):
            got.append(
                ast.Assign(
                    targets=[ast.Tuple(elts=[self.nm(n, ast.Store()) for n in mem_names], ctx=ast.Store())],
                    value=self.rt("mem_ops", []),
                )
            )
        if not self.asan:
            s_names = [
                "_H", "_ub", "_pb", "_uh", "_ph", "_uH", "_pH",
                "_ui", "_pi", "_uI", "_pI", "_uq", "_pq", "_uQ", "_pQ",
                "_uf", "_pf", "_uF", "_pF",
            ]
            if used_names is None or any(n in used_names for n in s_names):
                got.append(
                    ast.Assign(
                        targets=[ast.Tuple(elts=[self.nm(n, ast.Store()) for n in s_names], ctx=ast.Store())],
                        value=self.rt("struct_ops", []),
                    )
                )
        if self.uses_ftab:
            got.append(
                ast.Assign(
                    targets=[self.nm("_FTAB", ast.Store())],
                    value=ast.Attribute(value=self.nm("_rt"), attr="_ftab", ctx=ast.Load()),
                )
            )
        return got

    def _preamble_ftab(self) -> list[ast.stmt]:
        if not self.fn_hoist:
            return []
        stmts: list[ast.stmt] = []
        for _key, (hname, target) in self.fn_hoist.items():
            stmts.append(
                ast.Assign(
                    targets=[self.nm(hname, ast.Store())],
                    value=self.rt("reg_fn", [target]),
                )
            )
        return stmts

    def _preamble_float(self, used_names: set[str] | None = None) -> list[ast.stmt]:
        if not self.uses_float:
            return []
        out: list[ast.stmt] = []
        need_f32 = used_names is None or "_f32" in used_names or bool(self.f32_hoist)
        need_fdiv32 = used_names is None or "_fdiv32" in used_names
        if need_f32:
            self.used_py.add("_f32")
            out.append(
                ast.Assign(
                    targets=[self.nm("_f32", ast.Store())],
                    value=self.rt("select_f32", []),
                )
            )
        if need_fdiv32:
            self.used_py.add("_fdiv32")
            out.append(
                ast.Assign(
                    targets=[self.nm("_fdiv32", ast.Store())],
                    value=self.rt("select_fdiv32", []),
                )
            )
        for (_rounded, spelling), name in self.f32_hoist.items():
            call: ast.expr = ast.Call(
                func=self.nm("_f32"),
                args=[self._py_num(spelling)],
                keywords=[],
            )
            out.append(ast.Assign(targets=[self.nm(name, ast.Store())], value=call))
        return out

    def _preamble_entry(self) -> ast.stmt:
        call = ast.Call(
            func=ast.Attribute(value=self.nm("_rt"), attr="run_main", ctx=ast.Load()),
            args=[
                self.nm(self.main_py or "main"),
                ast.Attribute(value=self.nm("_sys"), attr="argv", ctx=ast.Load()),
                self.const(self.main_params),
            ],
            keywords=[],
        )
        return ast.If(
            test=ast.Compare(
                left=self.nm("__name__"),
                ops=[ast.Eq()],
                comparators=[self.const("__main__")],
            ),
            body=[
                ast.Expr(
                    value=ast.Call(
                        func=ast.Attribute(value=self.nm("_sys"), attr="exit", ctx=ast.Load()),
                        args=[call],
                        keywords=[],
                    )
                )
            ],
            orelse=[],
        )

    def _preamble_lmap(self) -> ast.stmt:
        keys: list[ast.expr] = []
        values: list[ast.expr] = []
        for (py, line), (file, cline, func) in sorted(self.lmap.items()):
            keys.append(ast.Tuple(elts=[self.const(py), self.const(line)], ctx=ast.Load()))
            values.append(
                ast.Tuple(
                    elts=[self.const(file), self.const(cline), self.const(func)],
                    ctx=ast.Load(),
                )
            )
        return ast.Assign(
            targets=[self.nm("_LMAP", ast.Store())],
            value=ast.Dict(keys=keys, values=values),
        )

    def register_global(self, decl: c_ast.Decl) -> None:
        storage = set(decl.storage or [])
        if "typedef" in storage:
            self.typedefs[decl.name] = self.type_of(decl.type)
            return
        if isinstance(decl.type, c_ast.FuncDecl):
            self.register_proto(decl)
            return
        name = decl.name
        if not name:
            self.type_of(decl.type)
            return
        if name in BUILTIN_OBJS or name in BUILTIN_FUNCS:
            if name in BUILTIN_FUNCS and name not in self.global_scope.table:
                self._reg_builtin_func(name, decl)
            return
        ty = self._finish_array(self.type_of(decl.type), decl.init)
        existing = self.global_scope.here(name) if name else None
        if existing is None:
            py = self.fresh(name)
            escaped = name in self.escapes and ty.kind in ("int", "float", "ptr")
            sym = Sym(name, py, ty, "global", escaped=escaped, init=decl.init, defined="extern" not in storage or decl.init is not None)
            if "extern" in storage and decl.init is None:
                sym.defined = False
            self.global_scope.table[name] = sym
            # constant record filled at emit if possible
        else:
            if not _ty_compat(existing.ty, ty):
                self.err(f"conflicting types for '{name}'", decl)
            if decl.init is not None:
                existing.init = decl.init
                existing.defined = True

    def register_proto(self, decl: c_ast.Decl) -> None:
        name = decl.name
        if name in BUILTIN_FUNCS:
            self._reg_builtin_func(name, decl)
            return
        ty = self.type_of(decl.type)
        existing = self.global_scope.here(name)
        if existing is None:
            py = self.fresh(name, "f_")
            self.global_scope.table[name] = Sym(name, py, ty, "func", defined=False)
        elif existing.kind == "func" and not _ty_compat(existing.ty, ty):
            self.err(f"conflicting types for '{name}'", decl)
        if "static" in (decl.storage or []):
            self.static_fns.add(self.global_scope.table[name].py)

    def _reg_builtin_func(self, name: str, decl: c_ast.Decl) -> None:
        if name in self.global_scope.table and self.global_scope.table[name].kind == "builtin":
            return
        ty = self.type_of(decl.type) if isinstance(decl.type, c_ast.FuncDecl) else self.VOID
        # Keep a real type so calls that go through the symbol still work;
        # gen_call short-circuits on BUILTIN_FUNCS before using it.
        py = "f_" + name
        self.used_py.add(py)
        self.global_scope.table[name] = Sym(name, py, ty if ty.kind == "func" else Ty("func", ret=self.INT, params=(), name="function"), "builtin", builtin=BUILTIN_FUNCS[name], defined=True)

    def register_func(self, fn: c_ast.FuncDef) -> None:
        decl = fn.decl
        name = decl.name
        if name in BUILTIN_FUNCS:
            self.err(f"cannot redefine builtin '{name}'", decl)
        ty = self.type_of(decl.type)
        existing = self.global_scope.here(name)
        if existing is None:
            py = self.fresh(name, "f_")
            self.global_scope.table[name] = Sym(name, py, ty, "func", defined=True)
        else:
            if existing.defined and existing.kind == "func":
                self.err(f"redefinition of '{name}'", decl)
            if existing.kind == "func" and not _ty_compat(existing.ty, ty):
                self.err(f"conflicting types for '{name}'", decl)
            existing.ty = ty
            existing.kind = "func"
            existing.defined = True
        if "static" in (decl.storage or []):
            self.static_fns.add(self.global_scope.table[name].py)
        self.fn_names.append(name)

    def emit_global(self, decl: c_ast.Decl) -> None:
        storage = set(decl.storage or [])
        if "typedef" in storage or isinstance(decl.type, c_ast.FuncDecl):
            return
        name = decl.name
        if not name:
            return
        if name in BUILTIN_OBJS or name in BUILTIN_FUNCS:
            return
        sym = self.global_scope.here(name)
        if sym is None:
            return
        # Only the declaration that owns the initializer (or the first one).
        if decl.init is None and sym.init is not None:
            return
        if decl.init is not sym.init and sym.init is not None:
            return
        if name in self._emitted_globals:
            return
        self._emitted_globals.add(name)
        try:
            if decl.init is not None and not isinstance(decl.init, c_ast.Constant):
                sym.init = self.const_eval(decl.init)  # type: ignore[assignment]
            elif isinstance(decl.init, c_ast.Constant) and decl.init.type not in ("string",):
                sym.init = self.const_eval(decl.init)  # type: ignore[assignment]
        except CError:
            pass
        self.func = None
        self.func_py = "<module>"
        self.inits.extend(self.apply_line(decl, self.init_stmts(sym, decl, static=True)))

    def _tail_returns(self, stmts: list[ast.stmt]) -> bool:
        """True when the last statement already returns, so a second return is dead."""
        return bool(stmts) and isinstance(stmts[-1], ast.Return)

    def _emit_body(self, fn: c_ast.FuncDef) -> list[ast.stmt]:
        kind = self._classify_func(fn)
        if kind == "plain":
            return self.gen_compound(fn.body, fresh=False)
        if kind == "simple":
            return self._emit_simple(fn)
        return self._emit_fsm(fn)

    def _classify_func(self, fn: c_ast.FuncDef) -> str:
        """plain: no goto and no Duff. simple: every goto is a forward exit.
        fsm: backward, into a loop/switch/if, or a case inside a loop.
        """
        labels: dict[str, c_ast.Node] = {}
        gotos: list[c_ast.Goto] = []
        at: dict[int, tuple] = {}
        loop_labels: dict[int, set[str]] = {}
        sw_labels: dict[int, set[str]] = {}
        duff = False
        has_setjmp = False
        seq = 0

        def walk(node, loops, switches, ifs, sw_depth, depth):
            nonlocal seq, duff, has_setjmp
            if node is None:
                return
            seq += 1
            if self._is_setjmp_call(node):
                has_setjmp = True
            if isinstance(node, c_ast.Label):
                if node.name in labels:
                    self.err(f"duplicate label '{node.name}'", node)
                labels[node.name] = node
                at[id(node)] = (seq, loops, switches, ifs)
                for lid in loops:
                    loop_labels.setdefault(lid, set()).add(node.name)
                for sid in switches:
                    sw_labels.setdefault(sid, set()).add(node.name)
            elif isinstance(node, c_ast.Goto):
                gotos.append(node)
                at[id(node)] = (seq, loops, switches, ifs)
            elif isinstance(node, (c_ast.Case, c_ast.Default)) and sw_depth is not None and depth > sw_depth:
                duff = True
            if isinstance(node, c_ast.Switch):
                child_sw = switches | {id(node)}
                for _, ch in node.children():
                    walk(ch, loops, child_sw, ifs, depth, depth)
                return
            if isinstance(node, (c_ast.While, c_ast.DoWhile, c_ast.For)):
                child_loops = loops | {id(node)}
                for _, ch in node.children():
                    walk(ch, child_loops, switches, ifs, sw_depth, depth + 1)
                return
            if isinstance(node, c_ast.If):
                # the branch matters: a label in the else of the goto's own if is not
                # in an enclosing block (goto into a sibling branch needs the FSM)
                walk(node.cond, loops, switches, ifs, sw_depth, depth)
                walk(node.iftrue, loops, switches, ifs | {(id(node), 1)}, sw_depth, depth)
                walk(node.iffalse, loops, switches, ifs | {(id(node), 2)}, sw_depth, depth)
                return
            if isinstance(node, c_ast.Compound):
                child_ifs = ifs | {(id(node), 0)}
                for _, ch in node.children():
                    walk(ch, loops, switches, child_ifs, sw_depth, depth)
                return
            for _, ch in node.children():
                walk(ch, loops, switches, ifs, sw_depth, depth)

        walk(fn.body, frozenset(), frozenset(), frozenset(), None, 0)
        self._label_ids = {name: i for i, name in enumerate(labels, start=1)}
        self._loop_label_names = loop_labels
        self._sw_label_names = sw_labels
        needs_fsm = duff or has_setjmp
        for g in gotos:
            if g.name not in labels:
                self.err(f"undefined label '{g.name}'", g)
            gp, gl, gs, gi = at[id(g)]
            lp, ll, ls, li = at[id(labels[g.name])]
            forward = lp > gp and ll <= gl and ls <= gs and li <= gi
            if not forward:
                needs_fsm = True
        if not gotos and not needs_fsm:
            return "plain"
        if needs_fsm:
            return "fsm"
        return "simple"

    def _emit_simple(self, fn: c_ast.FuncDef) -> list[ast.stmt]:
        self.simple_g = self.fresh("gt", "_")
        self.simple_mode = True
        self.simple_sw = []
        pre = [ast.Assign(targets=[self.nm(self.simple_g, ast.Store())], value=self.const(0))]
        try:
            body = self.gen_compound(fn.body, fresh=False)
        finally:
            self.simple_mode = False
            self.simple_g = None
            self.simple_sw = []
        return pre + body

    # -- finite-state goto / Duff ------------------------------------------

    def _fsm_reset(self) -> None:
        self._pc = self.fresh("pc", "_")
        self._fsm_blocks: list[list[ast.stmt]] = []
        self._fsm_sealed: list[bool] = []
        self._fsm_cur = 0
        self._fsm_open = False
        self._fsm_labels: dict[str, int] = {}
        self._fsm_fixups: list[tuple[ast.Assign, str, c_ast.Node]] = []
        self._fsm_brk: list[tuple[str, int, int | None]] = []
        self._fsm_sw: list[dict] = []
        self._fsm_capture_depth = 0
        self._fsm_sj_map: str | None = None
        self._fsm_sj_entries: list[tuple[int, str]] = []

    def _range_snap(self) -> tuple:
        return (
            dict(self.range_bits),
            dict(self.fit_bits),
            dict(self.proven_abs),
            set(self.nonneg),
            set(self.ptr_ge0),
            dict(self.cell_abs),
            dict(self.bounded),
            set(self.nonneg_expr),
        )

    def _range_restore(self, snap: tuple) -> None:
        rb, fb, pa, nn, pg, ca, bd, ne = snap
        self.range_bits = dict(rb)
        self.fit_bits = dict(fb)
        self.proven_abs = dict(pa)
        self.nonneg = set(nn)
        self.ptr_ge0 = set(pg)
        self.cell_abs = dict(ca)
        self.bounded = dict(bd)
        self.nonneg_expr = set(ne)

    def _fsm_new(self) -> int:
        self._fsm_blocks.append([])
        self._fsm_sealed.append(False)
        return len(self._fsm_blocks) - 1

    def _fsm_invalidate(self) -> None:
        """Joins and backward edges must not keep a range proved on one path."""
        sc: Scope | None = self.scope
        while sc is not None:
            for sym in sc.table.values():
                if sym.py is None:
                    continue
                if sym.ty.kind == "int":
                    self.range_bits[sym.py] = sym.ty.bits if sym.ty.signed else sym.ty.bits + 1
                    self.fit_bits.pop(sym.py, None)
                    self.proven_abs.pop(sym.py, None)
                    if sym.ty.signed:
                        self.nonneg.discard(sym.py)
                    else:
                        self.nonneg.add(sym.py)
                elif sym.ty.kind in ("ptr", "arr"):
                    self.ptr_ge0.discard(sym.py)
            sc = sc.parent
        for key in list(self.cell_abs):
            self.cell_abs[key] = None

    def _fsm_open_at(self, bid: int) -> None:
        self._fsm_cur = bid
        self._fsm_open = True
        self._fsm_sealed[bid] = False
        self._fsm_invalidate()

    def _fsm_ensure(self) -> None:
        if self._fsm_open:
            return
        if self._fsm_capture_depth:
            # Unreachable statements after a goto stay in this captured list.
            self._fsm_open = True
            return
        self._fsm_open_at(self._fsm_new())

    def _pc_jump(self, target: int) -> list[ast.stmt]:
        return [
            ast.Assign(targets=[self.nm(self._pc, ast.Store())], value=self.const(target)),
            ast.Continue(),
        ]

    def _fsm_jump_to(self, target: int) -> None:
        if not self._fsm_open:
            return
        self._fsm_blocks[self._fsm_cur].extend(self._pc_jump(target))
        self._fsm_sealed[self._fsm_cur] = True
        self._fsm_open = False

    def _fsm_split(self, test: ast.expr, a: int, b: int) -> None:
        self._fsm_blocks[self._fsm_cur].append(
            ast.If(test=test, body=self._pc_jump(a), orelse=self._pc_jump(b))
        )
        self._fsm_sealed[self._fsm_cur] = True
        self._fsm_open = False

    def _fsm_add(self, stmts: list[ast.stmt]) -> None:
        self._fsm_ensure()
        self._fsm_blocks[self._fsm_cur].extend(stmts)

    def _emit_fsm(self, fn: c_ast.FuncDef) -> list[ast.stmt]:
        self.simple_mode = False
        self._fsm_reset()
        self._fsm_prologue: list[ast.stmt] = []
        entry = self._fsm_new()
        self._fsm_open_at(entry)
        if isinstance(fn.body, c_ast.Compound):
            for it in fn.body.block_items or []:
                self._fsm_stmt(it)
        elif fn.body is not None:
            self._fsm_stmt(fn.body)
        if self._fsm_open:
            self._fsm_blocks[self._fsm_cur].append(ast.Break())
            self._fsm_sealed[self._fsm_cur] = True
            self._fsm_open = False
        for ph, name, node in self._fsm_fixups:
            bid = self._fsm_labels.get(name)
            if bid is None:
                self.err(f"undefined label '{name}'", node)
            ph.value = self.const(bid)
        bodies: list[list[ast.stmt]] = []
        for i, blk in enumerate(self._fsm_blocks):
            if not blk:
                blk = [ast.Break()]
            elif not self._fsm_sealed[i]:
                blk = blk + [ast.Break()]
            bodies.append(blk)
        orelse: list[ast.stmt] = [ast.Break()]
        for i in range(len(bodies) - 1, -1, -1):
            orelse = [
                ast.If(
                    test=ast.Compare(
                        left=self.nm(self._pc), ops=[ast.Eq()], comparators=[self.const(i)]
                    ),
                    body=bodies[i],
                    orelse=orelse,
                )
            ]
        loop_body = orelse
        if self._fsm_sj_entries:
            assert self._fsm_sj_map is not None
            e_nm = ast.Name(id="_sje", ctx=ast.Load())
            ent_nm = ast.Name(id="_sj_ent", ctx=ast.Load())
            val_expr = ast.BoolOp(
                op=ast.Or(),
                values=[ast.Attribute(value=e_nm, attr="val", ctx=ast.Load()), self.const(1)],
            )
            dispatch: list[ast.stmt] = []
            for idx in range(len(self._fsm_sj_entries) - 1, -1, -1):
                _bid, vv = self._fsm_sj_entries[idx]
                dispatch = [
                    ast.If(
                        test=ast.Compare(
                            left=ast.Subscript(value=ent_nm, slice=self.const(1), ctx=ast.Load()),
                            ops=[ast.Eq()],
                            comparators=[self.const(idx)],
                        ),
                        body=[ast.Assign(targets=[self.nm(vv, ast.Store())], value=val_expr)],
                        orelse=dispatch,
                    )
                ]
            handler = ast.ExceptHandler(
                type=ast.Attribute(value=self.nm("_rt"), attr="LongJmp", ctx=ast.Load()),
                name="_sje",
                body=[
                    ast.Assign(
                        targets=[ast.Name(id="_sj_ent", ctx=ast.Store())],
                        value=ast.Call(
                            func=ast.Attribute(value=self.nm(self._fsm_sj_map), attr="get", ctx=ast.Load()),
                            args=[ast.Attribute(value=e_nm, attr="buf", ctx=ast.Load())],
                            keywords=[],
                        ),
                    ),
                    ast.If(
                        test=ast.Compare(left=ent_nm, ops=[ast.Is()], comparators=[self.const(None)]),
                        body=[ast.Raise()],
                        orelse=[],
                    ),
                    ast.Assign(
                        targets=[self.nm(self._pc, ast.Store())],
                        value=ast.Subscript(value=ent_nm, slice=self.const(0), ctx=ast.Load()),
                    ),
                    *dispatch,
                    ast.Continue(),
                ],
            )
            loop_body = [ast.Try(body=orelse, handlers=[handler], orelse=[], finalbody=[])]
        return self._fsm_prologue + [
            ast.Assign(targets=[self.nm(self._pc, ast.Store())], value=self.const(0)),
            ast.While(test=self.const(True), body=loop_body, orelse=[]),
        ]

    def _fsm_hoist_setjmp(self, node: c_ast.Node | None) -> list[int]:
        calls = self._find_all_setjmp(node)
        if not calls:
            return []
        if self._fsm_sj_map is None:
            self._fsm_sj_map = self.fresh("sj", "_")
            self._fsm_prologue.append(
                ast.Assign(
                    targets=[self.nm(self._fsm_sj_map, ast.Store())],
                    value=ast.Dict(keys=[], values=[]),
                )
            )
        bound: list[int] = []
        for sj in calls:
            if id(sj) in self._sj_subst:
                continue
            if not sj.args or not sj.args.exprs:
                self.err("setjmp needs a jmp_buf", sj)
            self._fsm_ensure()
            jb, _ = self.gen_expr(sj.args.exprs[0])
            vv = self.fresh("sjv", "_")
            self.used_py.add(vv)
            resume_bid = self._fsm_new()
            sj_idx = len(self._fsm_sj_entries)
            self._fsm_sj_entries.append((resume_bid, vv))
            self._fsm_blocks[self._fsm_cur].extend(
                self.apply_line(
                    sj,
                    [
                        ast.Assign(
                            targets=[
                                ast.Subscript(
                                    value=self.nm(self._fsm_sj_map), slice=jb, ctx=ast.Store()
                                )
                            ],
                            value=ast.Tuple(
                                elts=[self.const(resume_bid), self.const(sj_idx)], ctx=ast.Load()
                            ),
                        ),
                        ast.Assign(targets=[self.nm(vv, ast.Store())], value=self.const(0)),
                    ],
                )
            )
            self._fsm_jump_to(resume_bid)
            self._fsm_open_at(resume_bid)
            self._sj_subst[id(sj)] = vv
            bound.append(id(sj))
        return bound

    def _fsm_stmt(self, node: c_ast.Node) -> None:
        if isinstance(node, c_ast.Compound):
            self.push()
            for it in node.block_items or []:
                self._fsm_stmt(it)
            self.pop()
            return
        if isinstance(node, c_ast.Label):
            self._fsm_label(node)
            return
        if isinstance(node, c_ast.Goto):
            self._fsm_goto(node)
            return
        if isinstance(node, c_ast.If):
            self._fsm_if(node)
            return
        if isinstance(node, c_ast.While):
            self._fsm_while(node)
            return
        if isinstance(node, c_ast.DoWhile):
            self._fsm_do(node)
            return
        if isinstance(node, c_ast.For):
            self._fsm_for(node)
            return
        if isinstance(node, c_ast.Switch):
            self._fsm_switch(node)
            return
        if isinstance(node, c_ast.Case):
            self._fsm_case(node, default=False)
            return
        if isinstance(node, c_ast.Default):
            self._fsm_case(node, default=True)
            return
        if isinstance(node, c_ast.Return):
            bound = self._fsm_hoist_setjmp(node.expr)
            try:
                self._fsm_add(self.apply_line(node, self.gen_return(node)))
            finally:
                for k in bound:
                    self._sj_subst.pop(k, None)
            self._fsm_sealed[self._fsm_cur] = True
            self._fsm_open = False
            return
        if isinstance(node, c_ast.Break):
            self._fsm_break(node)
            return
        if isinstance(node, c_ast.Continue):
            self._fsm_cont(node)
            return
        if isinstance(node, c_ast.EmptyStatement):
            return
        if isinstance(node, c_ast.DeclList):
            for d in node.decls:
                self._fsm_stmt(d)
            return
        if (isinstance(node, c_ast.Decl) and node.init is None and node.name
                and not isinstance(node.type, c_ast.FuncDecl)
                and not set(node.storage or []) & {"static", "extern", "typedef"}):
            # a goto may jump past the declaration into its block (C allows it):
            # the object (slot for &x, array, struct) is created at function entry
            self._fsm_prologue.extend(self._gen_stmt_core(node))
            return
        bound = self._fsm_hoist_setjmp(node)
        try:
            self._fsm_add(self.apply_line(node, self._gen_stmt_core(node)))
        finally:
            for k in bound:
                self._sj_subst.pop(k, None)

    def _fsm_label(self, node: c_ast.Label) -> None:
        if node.name in self._fsm_labels:
            self.err(f"duplicate label '{node.name}'", node)
        bid = self._fsm_new()
        self._fsm_labels[node.name] = bid
        if self._fsm_open:
            self._fsm_jump_to(bid)
        self._fsm_open_at(bid)
        if node.stmt is not None:
            self._fsm_stmt(node.stmt)

    def _fsm_goto(self, node: c_ast.Goto) -> None:
        self._fsm_ensure()
        ph = ast.Assign(targets=[self.nm(self._pc, ast.Store())], value=self.const(-1))
        self._fsm_fixups.append((ph, node.name, node))
        blk = self._fsm_blocks[self._fsm_cur]
        blk.extend(self.apply_line(node, [ph, ast.Continue()]))
        self._fsm_sealed[self._fsm_cur] = True
        self._fsm_open = False

    def _fsm_if(self, node: c_ast.If) -> None:
        # An if with no label, loop, switch, or setjmp inside is ordinary Python.
        bound = self._fsm_hoist_setjmp(node.cond)
        if not self._needs_blocks(node.iftrue) and not self._needs_blocks(node.iffalse):
            try:
                self._fsm_inline_if(node)
            finally:
                for k in bound:
                    self._sj_subst.pop(k, None)
            return
        self._fsm_ensure()
        try:
            ce, ct = self.gen_expr(node.cond)
        finally:
            for k in bound:
                self._sj_subst.pop(k, None)
        test = self.as_bool(ce, ct)
        then_b = self._fsm_new()
        else_b = self._fsm_new()
        join_b = self._fsm_new()
        arm = ast.If(test=test, body=self._pc_jump(then_b), orelse=self._pc_jump(else_b))
        self._fsm_blocks[self._fsm_cur].extend(self.apply_line(node, [arm]))
        self._fsm_sealed[self._fsm_cur] = True
        self._fsm_open = False
        self._fsm_open_at(then_b)
        if node.iftrue is not None:
            self._fsm_stmt(node.iftrue)
        if self._fsm_open:
            self._fsm_jump_to(join_b)
        self._fsm_open_at(else_b)
        if node.iffalse is not None:
            self._fsm_stmt(node.iffalse)
        if self._fsm_open:
            self._fsm_jump_to(join_b)
        self._fsm_open_at(join_b)

    def _needs_blocks(self, node: c_ast.Node | None) -> bool:
        if node is None:
            return False
        if (isinstance(node, (c_ast.Label, c_ast.While, c_ast.DoWhile, c_ast.For, c_ast.Switch, c_ast.Case, c_ast.Default))
                or self._is_setjmp_call(node)):
            return True
        for _, ch in node.children():
            if self._needs_blocks(ch):
                return True
        return False

    def _stmts_exit(self, stmts: list[ast.stmt]) -> bool:
        if not stmts:
            return False
        last = stmts[-1]
        if isinstance(last, (ast.Continue, ast.Return, ast.Break)):
            return True
        if isinstance(last, ast.If):
            return self._stmts_exit(last.body) and self._stmts_exit(last.orelse)
        return False

    def _fsm_capture(self, node: c_ast.Node | None) -> list[ast.stmt]:
        if node is None:
            return []
        buf: list[ast.stmt] = []
        saved = (self._fsm_blocks, self._fsm_sealed, self._fsm_cur, self._fsm_open)
        self._fsm_blocks = [buf]
        self._fsm_sealed = [False]
        self._fsm_cur = 0
        self._fsm_open = True
        self._fsm_capture_depth += 1
        try:
            self._fsm_stmt(node)
        finally:
            self._fsm_capture_depth -= 1
            self._fsm_blocks, self._fsm_sealed, self._fsm_cur, self._fsm_open = saved
        return buf

    def _fsm_inline_if(self, node: c_ast.If) -> None:
        self._fsm_ensure()
        ce, ct = self.gen_expr(node.cond)
        test = self.as_bool(ce, ct)
        snap = self._range_snap()
        then_body = self._fsm_capture(node.iftrue)
        self._range_restore(snap)
        else_body = self._fsm_capture(node.iffalse) if node.iffalse is not None else []
        self._range_restore(snap)
        self._fsm_invalidate()
        if not then_body:
            then_body = [ast.Pass()]
        arm = ast.If(test=test, body=then_body, orelse=else_body)
        self._fsm_blocks[self._fsm_cur].extend(self.apply_line(node, [arm]))
        if self._stmts_exit(then_body) and (node.iffalse is not None and self._stmts_exit(else_body)):
            self._fsm_sealed[self._fsm_cur] = True
            self._fsm_open = False

    def _fsm_while(self, node: c_ast.While) -> None:
        self._saturate_loop(node.cond, node.stmt)
        head, body, after = self._fsm_new(), self._fsm_new(), self._fsm_new()
        self._fsm_jump_to(head)
        self._fsm_open_at(head)
        bound = self._fsm_hoist_setjmp(node.cond)
        try:
            ce, ct = self.gen_expr(node.cond)
        finally:
            for k in bound:
                self._sj_subst.pop(k, None)
        self._fsm_split(self._not(self.as_bool(ce, ct)), after, body)
        self._fsm_open_at(body)
        self._fsm_brk.append(("loop", after, head))
        if node.stmt is not None:
            self._fsm_stmt(node.stmt)
        self._fsm_brk.pop()
        if self._fsm_open:
            self._fsm_jump_to(head)
        self._fsm_open_at(after)

    def _fsm_do(self, node: c_ast.DoWhile) -> None:
        self._saturate_loop(node.stmt, node.cond)
        body, cond_b, after = self._fsm_new(), self._fsm_new(), self._fsm_new()
        self._fsm_jump_to(body)
        self._fsm_open_at(body)
        self._fsm_brk.append(("loop", after, cond_b))
        if node.stmt is not None:
            self._fsm_stmt(node.stmt)
        self._fsm_brk.pop()
        if self._fsm_open:
            self._fsm_jump_to(cond_b)
        self._fsm_open_at(cond_b)
        bound = self._fsm_hoist_setjmp(node.cond)
        try:
            ce, ct = self.gen_expr(node.cond)
        finally:
            for k in bound:
                self._sj_subst.pop(k, None)
        self._fsm_split(self.as_bool(ce, ct), body, after)
        self._fsm_open_at(after)

    def _fsm_for(self, node: c_ast.For) -> None:
        self.push()
        if node.init is not None:
            if isinstance(node.init, c_ast.DeclList):
                for d in node.init.decls:
                    self._fsm_stmt(d)
            else:
                self._fsm_stmt(node.init)
        self._saturate_loop(node.cond, node.next, node.stmt)
        head, body, step, after = self._fsm_new(), self._fsm_new(), self._fsm_new(), self._fsm_new()
        self._fsm_jump_to(head)
        self._fsm_open_at(head)
        if node.cond is None:
            self._fsm_jump_to(body)
        else:
            bound = self._fsm_hoist_setjmp(node.cond)
            try:
                ce, ct = self.gen_expr(node.cond)
            finally:
                for k in bound:
                    self._sj_subst.pop(k, None)
            self._fsm_split(self._not(self.as_bool(ce, ct)), after, body)
        self._fsm_open_at(body)
        self._fsm_brk.append(("loop", after, step))
        if node.stmt is not None:
            self._fsm_stmt(node.stmt)
        self._fsm_brk.pop()
        if self._fsm_open:
            self._fsm_jump_to(step)
        self._fsm_open_at(step)
        if node.next is not None:
            self._fsm_stmt(node.next)
        if self._fsm_open:
            self._fsm_jump_to(head)
        self.pop()
        self._fsm_open_at(after)

    def _fsm_switch(self, node: c_ast.Switch) -> None:
        bound = self._fsm_hoist_setjmp(node.cond)
        self._fsm_ensure()
        try:
            ce, ct = self.gen_expr(node.cond)
        finally:
            for k in bound:
                self._sj_subst.pop(k, None)
        ce, ct = self.promote(ce, ct)
        if ct.kind != "int":
            self.err("switch quantity is not an integer", node)
        tmp = self.tmp()
        self._fsm_blocks[self._fsm_cur].extend(
            self.apply_line(node, [ast.Assign(targets=[self.nm(tmp, ast.Store())], value=ce)])
        )
        disp, after = self._fsm_new(), self._fsm_new()
        self._fsm_jump_to(disp)
        sw: dict = {"after": after, "cases": [], "default": None, "tmp": tmp}
        self._fsm_sw.append(sw)
        self._fsm_brk.append(("switch", after, None))
        # Body is reached only through a case. An open dead block would fall into
        # the first case and run statements that C skips.
        self._fsm_open = False
        if node.stmt is not None:
            self._fsm_stmt(node.stmt)
        self._fsm_brk.pop()
        self._fsm_sw.pop()
        if self._fsm_open:
            self._fsm_jump_to(after)
        disp_body: list[ast.stmt] = []
        seen: set[int] = set()
        for val, bid in sw["cases"]:
            if val in seen:
                continue
            seen.add(val)
            disp_body.append(
                ast.If(
                    test=ast.Compare(
                        left=self.nm(tmp), ops=[ast.Eq()], comparators=[self.const(val)]
                    ),
                    body=self._pc_jump(bid),
                    orelse=[],
                )
            )
        tail = sw["default"] if sw["default"] is not None else after
        disp_body.extend(self._pc_jump(tail))
        self._fsm_blocks[disp] = disp_body
        self._fsm_sealed[disp] = True
        self._fsm_open_at(after)

    def _fsm_case(self, node: c_ast.Node, default: bool) -> None:
        if not self._fsm_sw:
            self.err("case label outside switch", node)
        bid = self._fsm_new()
        sw = self._fsm_sw[-1]
        if default:
            if sw["default"] is not None:
                self.err("multiple default labels", node)
            sw["default"] = bid
        else:
            assert isinstance(node, c_ast.Case)
            sw["cases"].append((self.const_eval(node.expr), bid))
        if self._fsm_open:
            self._fsm_jump_to(bid)
        self._fsm_open_at(bid)
        stmts = node.stmts if isinstance(node, (c_ast.Case, c_ast.Default)) else []
        for s in stmts or []:
            self._fsm_stmt(s)

    def _fsm_break(self, node: c_ast.Node) -> None:
        if not self._fsm_brk:
            self.err("break outside loop", node)
        self._fsm_ensure()
        self._fsm_jump_to(self._fsm_brk[-1][1])

    def _fsm_cont(self, node: c_ast.Node) -> None:
        for kind, _after, cont in reversed(self._fsm_brk):
            if kind == "loop" and cont is not None:
                self._fsm_ensure()
                self._fsm_jump_to(cont)
                return
        self.err("continue outside loop", node)

    def emit_func(self, fn: c_ast.FuncDef) -> None:
        decl = fn.decl
        name = decl.name
        sym = self.global_scope.table[name]
        fty = sym.ty
        assert fty.ret is not None
        self.func = name
        self.func_py = sym.py
        self.func_ret = fty.ret
        self.globals_assigned = set()
        self.fit_bits = {}
        self.range_bits = {}
        self.nonneg = set()
        self.cell_abs = {}
        self.proven_abs = {}
        self.loop_entry = {}
        self.range_trips = []
        self.arr_bad = set()
        self._mark_arr_bad(fn)
        self.tmp_i = 0
        self.push()
        cparams = []
        variadic = False
        if isinstance(decl.type, c_ast.FuncDecl) and decl.type.args is not None:
            for p in decl.type.args.params:
                if isinstance(p, c_ast.EllipsisParam):
                    variadic = True
                    continue
                if self._is_void_param(p):
                    continue
                cparams.append(p)
        # Variadic user functions receive extra arguments in *__cpy_va.
        if cparams and fn.param_decls and all(isinstance(p, c_ast.ID) for p in cparams):
            by = {d.name: d for d in fn.param_decls if isinstance(d, c_ast.Decl) and d.name}
            new_params: list[Ty] = []
            new_nodes = []
            for p in cparams:
                d = by.get(p.name)
                if d is None:
                    new_params.append(self.INT)
                    new_nodes.append(p)
                    continue
                pt = self.type_of(d.type)
                if pt.kind == "arr":
                    pt = self.pointer(pt.pointee)  # type: ignore[arg-type]
                if pt.kind == "func":
                    pt = self.pointer(pt)
                new_params.append(pt)
                new_nodes.append(d)
            fty = Ty("func", ret=fty.ret, params=tuple(new_params), variadic=False, name="function")
            sym.ty = fty
            self.func_ret = fty.ret
            cparams = new_nodes
        py_args: list[ast.arg] = []
        bindings: list[ast.stmt] = []
        assert fty.params is not None
        for pnode, pty in zip(cparams, fty.params):
            pname = pnode.name or "arg"
            if self.scope.here(pname):
                self.err(f"redefinition of parameter '{pname}'", pnode)
            escaped = pname in self.escapes and pty.kind in ("int", "float", "ptr")
            if escaped:
                raw = self.fresh("_a_" + pname, "")
                # fresh with prefix "" still adds prefix logic. force a name:
                raw = self.tmp()
                py_args.append(ast.arg(arg=raw))
                py = self.fresh(pname)
                psym = Sym(pname, py, pty, "param", escaped=True)
                self.scope.table[pname] = psym
                bindings.append(
                    ast.Assign(
                        targets=[self.nm(py, ast.Store())],
                        value=self.rt("slot", [self.const(self.fmt(pty)), self.nm(raw)]),
                    )
                )
            else:
                if self._is_agg(pty):
                    raw = self.tmp()
                    py_args.append(ast.arg(arg=raw))
                    py = self.fresh(pname)
                    self.scope.table[pname] = Sym(pname, py, pty, "param", escaped=False)
                    n = self.sizeof(self.resolve(pty))
                    bindings.append(
                        ast.Assign(
                            targets=[self.nm(py, ast.Store())],
                            value=self.rt("arr", [self.const(n), self.const("B")]),
                        )
                    )
                    bindings.append(
                        ast.Expr(value=self.rt("memcpy", [self.nm(py), self.nm(raw), self.const(n)]))
                    )
                    self.ptr_ge0.add(py)
                else:
                    py = self.fresh(pname)
                    py_args.append(ast.arg(arg=py))
                    self.scope.table[pname] = Sym(pname, py, pty, "param", escaped=False)
                    if pty.kind == "int":
                        self.note_stored(py, pty, self.nm(py))
        if name == "main":
            self.main_py = sym.py
            self.main_params = len(cparams)
        body = bindings + self._emit_body(fn)
        if fty.ret.kind != "void" and not self._is_agg(fty.ret) and not self._tail_returns(body):
            if fty.ret.kind == "float":
                body.append(ast.Return(value=self._float_zero(fty.ret)))
            else:
                body.append(ast.Return(value=self.const(0)))
        if not body:
            body = [ast.Pass()]
        if self.globals_assigned:
            body.insert(0, ast.Global(names=sorted(self.globals_assigned)))
        self.pop()
        self.func = None
        self.func_py = "<module>"
        fn_ast = ast.FunctionDef(
            name=sym.py,
            args=ast.arguments(
                posonlyargs=[],
                args=py_args,
                vararg=ast.arg(arg="__cpy_va") if variadic else None,
                kwonlyargs=[],
                kw_defaults=[],
                kwarg=None,
                defaults=[],
            ),
            body=body,
            decorator_list=[],
            returns=None,
            type_comment=None,
        )
        self.funcs_ast.append(fn_ast)


def _ty_compat(a: Ty, b: Ty) -> bool:
    if a.kind == "func" and b.kind == "func":
        return a.ret is not None and b.ret is not None and same(a.ret, b.ret) and a.params == b.params and a.variadic == b.variadic
    return same(a, b)


def _cdiv(a: int, b: int) -> int:
    if a >= 0 and b > 0:
        return a // b
    q = a // b
    if q < 0 and a % b:
        q += 1
    return q


def _cmod(a: int, b: int) -> int:
    if a >= 0 and b > 0:
        return a % b
    r = a % b
    if r and ((a < 0) != (b < 0)):
        r -= b
    return r


_HEADER = '''# generated by cpyast — C translated to a Python ast.Module
# codegen follows otcc_py: signed arithmetic is plain Python int;
# unsigned arithmetic stays lazy and is reduced to the C width at observation
'''


_KW_DECL = frozenset(
    """
void char short int long float double signed unsigned _Bool _Complex
struct union enum const volatile restrict extern static auto register
inline typedef __int128 _Alignas _Alignof _Atomic
""".split()
)


def _scan_c(src: str) -> list[tuple]:
    i = 0
    n = len(src)
    out: list[tuple] = []
    while i < n:
        c = src[i]
        if c == "\n":
            out.append(("nl", c, i, i + 1))
            i += 1
            continue
        if c in " \t\r\v\f":
            j = i + 1
            while j < n and src[j] in " \t\r\v\f":
                j += 1
            out.append(("ws", src[i:j], i, j))
            i = j
            continue
        if c == "#" and (i == 0 or src[i - 1] == "\n"):
            j = src.find("\n", i)
            if j < 0:
                j = n
            out.append(("pp", src[i:j], i, j))
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            if j < 0:
                j = n
            out.append(("ws", src[i:j], i, j))
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(("ws", src[i:j], i, j))
            i = j
            continue
        if c in "\"'":
            quote = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == quote:
                    j += 1
                    break
                j += 1
            out.append(("str", src[i:j], i, j))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            out.append(("id", src[i:j], i, j))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i + 1
            while j < n:
                ch = src[j]
                if ch in "0123456789.xXabcdefABCDEF_uUlLpP":
                    j += 1
                    continue
                if ch in "+-" and src[j - 1] in "eEpP":
                    j += 1
                    continue
                break
            out.append(("num", src[i:j], i, j))
            i = j
            continue
        out.append(("op", c, i, i + 1))
        i += 1
    return out


def _typedef_names(items: list[tuple[str, str]]) -> list[str]:
    names: list[str] = []
    star: list[str] = []
    depth_b = depth_p = depth_k = 0
    skip_tag = False
    prev: tuple[str, str] | None = None
    for kind, text in items:
        if kind == "op":
            if text == "{":
                depth_b += 1
            elif text == "}":
                depth_b = max(0, depth_b - 1)
            elif text == "(":
                depth_p += 1
            elif text == ")":
                depth_p = max(0, depth_p - 1)
            elif text == "[":
                depth_k += 1
            elif text == "]":
                depth_k = max(0, depth_k - 1)
            if text in ("struct", "union", "enum"):
                skip_tag = True
            prev = ("op", text)
            continue
        if text in ("struct", "union", "enum"):
            skip_tag = True
            prev = ("id", text)
            continue
        if skip_tag and depth_b == 0 and depth_p == 0:
            skip_tag = False
            prev = ("id", text)
            continue
        if text not in _KW_DECL:
            if depth_b == 0 and depth_p == 0 and depth_k == 0:
                names.append(text)
            elif depth_b == 0 and depth_p == 1 and depth_k == 0 and prev == ("op", "*"):
                star.append(text)
        prev = ("id", text)
    if star:
        return [star[-1]]
    return names


def _insert_implicit_int(src: str) -> str:
    """Give K&R implicit-int file-scope declarations a type pycparser will accept.

    `_,x; p(n){` is not a declaration start, so the parser rejects it. Inserting
    `int` only runs after a parse failure, and only in front of a bare identifier
    that begins an external declaration.
    """
    toks = _scan_c(src)
    n = len(toks)
    typedefs: set[str] = set()
    brace: list[str] = []
    paren = 0
    brack = 0
    at = True
    pending = False
    prev = ""
    inserts: list[int] = []

    def next_sig(j: int) -> int:
        while j < n and toks[j][0] in ("ws", "nl", "pp"):
            j += 1
        return j

    i = 0
    while i < n:
        kind, text, start, end = toks[i]
        if kind in ("ws", "nl", "pp", "str", "num"):
            i += 1
            continue
        if kind == "op":
            if text == "{":
                if pending and paren == 0 and brack == 0:
                    brace.append("agg")
                elif not brace and paren == 0 and brack == 0 and prev in (")", ";"):
                    brace.append("fn")
                else:
                    brace.append("blk")
                pending = False
                at = False
            elif text == "}":
                kindb = brace.pop() if brace else "blk"
                if not brace and paren == 0 and brack == 0 and kindb == "fn":
                    at = True
            elif text == "(":
                paren += 1
                pending = False
                at = False
            elif text == ")":
                paren = max(0, paren - 1)
            elif text == "[":
                brack += 1
                pending = False
            elif text == "]":
                brack = max(0, brack - 1)
            elif text == ";" and not brace and paren == 0 and brack == 0:
                at = True
                pending = False
            elif pending and text not in ("*",):
                pending = False
            prev = text
            i += 1
            continue
        # identifier
        if at and not brace and paren == 0 and brack == 0:
            if text == "typedef":
                j = i + 1
                depth_b = depth_p = depth_k = 0
                body: list[tuple[str, str]] = []
                while j < n:
                    k, t, _s, _e = toks[j]
                    if k == "op" and t == ";" and depth_b == 0 and depth_p == 0 and depth_k == 0:
                        break
                    if k == "op":
                        if t == "{":
                            depth_b += 1
                        elif t == "}":
                            depth_b = max(0, depth_b - 1)
                        elif t == "(":
                            depth_p += 1
                        elif t == ")":
                            depth_p = max(0, depth_p - 1)
                        elif t == "[":
                            depth_k += 1
                        elif t == "]":
                            depth_k = max(0, depth_k - 1)
                        body.append(("op", t))
                    elif k == "id":
                        body.append(("id", t))
                    j += 1
                typedefs.update(_typedef_names(body))
                i = j + 1
                at = True
                pending = False
                prev = ";"
                continue
            if text in ("struct", "union", "enum"):
                pending = True
                at = False
                prev = text
                i += 1
                continue
            if text in _KW_DECL or text in typedefs:
                at = False
                prev = text
                i += 1
                continue
            nxt = next_sig(i + 1)
            if nxt < n and toks[nxt][0] == "op" and toks[nxt][1] in (",", ";", "("):
                inserts.append(start)
            at = False
            prev = text
            i += 1
            continue
        if text in ("struct", "union", "enum") and paren == 0:
            pending = True
        elif pending:
            pending = True  # tag name; `{` still closes the aggregate
        prev = text
        i += 1
    if not inserts:
        return src
    out = src
    for pos in reversed(inserts):
        out = out[:pos] + "int " + out[pos:]
    return out


def compile_c(
    source: str,
    filename: str = "<input>",
    *,
    mlong: int = 64,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    undefs: list[str] | None = None,
    trap: bool = False,
    asan: bool = True,
    float_eval: str = "float",
    line_buffered: bool = False,
) -> Compiled:
    pp = PP(mlong=mlong, includes=list(include_dirs or []))
    for d in defines or []:
        pp.define_cli(d)
    for u in undefs or []:
        pp.undef_cli(u)
    try:
        pre = preprocess(source, filename, pp)
    except PreprocessError as e:
        raise CError(str(e)) from e
    try:
        tree = c_parser.CParser().parse(pre, filename)
    except c_parser.ParseError as e:
        fixed = _insert_implicit_int(pre)
        if fixed == pre:
            raise CError(f"{filename}: error: {e}") from e
        try:
            tree = c_parser.CParser().parse(fixed, filename)
        except c_parser.ParseError:
            raise CError(f"{filename}: error: {e}") from e
        pre = fixed
    comp = Compiler(mlong=mlong, trap=trap, asan=asan, float_eval=float_eval, line_buffered=line_buffered)
    comp.file = filename
    try:
        mod = comp.build(tree)
    except CError:
        raise
    try:
        text = ast.unparse(mod)
    except Exception as e:
        raise CError(f"internal: python ast unparse failed: {e}") from e
    return Compiled(
        python=_HEADER + text + "\n",
        module=mod,
        preprocessed=pre,
        main_py=comp.main_py,
        main_params=comp.main_params,
        functions=comp.fn_names,
        static_functions=set(comp.static_fns),
    )


def _rename_decl_id(node: object, new_name: str) -> None:
    if isinstance(node, c_ast.TypeDecl):
        node.declname = new_name
    elif isinstance(node, (c_ast.PtrDecl, c_ast.ArrayDecl, c_ast.FuncDecl)):
        _rename_decl_id(node.type, new_name)


def _mangle_tu_statics(tree: c_ast.FileAST, prefix: str) -> None:
    """Alpha-rename file-scope static functions and objects in a TU to prevent cross-TU clashes."""
    statics: set[str] = set()
    for ext in tree.ext:
        if isinstance(ext, c_ast.FuncDef):
            if "static" in (ext.decl.storage or []) and ext.decl.name:
                statics.add(ext.decl.name)
        elif isinstance(ext, c_ast.Decl):
            if "static" in (ext.storage or []) and ext.name:
                statics.add(ext.name)
    if not statics:
        return

    def walk(node: object, scopes: list[set[str]]) -> None:
        if node is None:
            return
        if isinstance(node, c_ast.ID):
            if node.name in statics and not any(node.name in s for s in scopes):
                node.name = prefix + node.name
            return
        if isinstance(node, c_ast.StructRef):
            walk(node.name, scopes)
            return
        if isinstance(node, c_ast.NamedInitializer):
            walk(node.expr, scopes)
            return
        if isinstance(node, (c_ast.Goto,)):
            return
        if isinstance(node, c_ast.Label):
            walk(node.stmt, scopes)
            return
        if isinstance(node, c_ast.Compound):
            cur: set[str] = set()
            scopes.append(cur)
            for item in (node.block_items or []):
                if isinstance(item, c_ast.Decl):
                    walk(item.init, scopes)
                    if item.name:
                        cur.add(item.name)
                else:
                    walk(item, scopes)
            scopes.pop()
            return
        if isinstance(node, c_ast.For):
            cur = set()
            scopes.append(cur)
            if isinstance(node.init, c_ast.DeclList):
                for d in (node.init.decls or []):
                    walk(d.init, scopes)
                    if d.name:
                        cur.add(d.name)
            else:
                walk(node.init, scopes)
            walk(node.cond, scopes)
            walk(node.next, scopes)
            walk(node.stmt, scopes)
            scopes.pop()
            return
        if isinstance(node, c_ast.Node):
            for _, child in node.children():
                walk(child, scopes)

    for ext in tree.ext:
        if isinstance(ext, c_ast.FuncDef):
            if ext.decl.name in statics:
                ext.decl.name = prefix + ext.decl.name
                _rename_decl_id(ext.decl.type, ext.decl.name)
            params: set[str] = set()
            if isinstance(ext.decl.type, c_ast.FuncDecl) and ext.decl.type.args:
                for p in (ext.decl.type.args.params or []):
                    if isinstance(p, c_ast.Decl) and p.name:
                        params.add(p.name)
                    elif isinstance(p, c_ast.ID):
                        params.add(p.name)
            walk(ext.body, [params])
        elif isinstance(ext, c_ast.Decl):
            if ext.name in statics:
                ext.name = prefix + ext.name
                _rename_decl_id(ext.type, ext.name)
            if ext.init is not None:
                walk(ext.init, [])


_COMPACT_RT_CACHE: str | None = None
_COMPACT_STDIO_CACHE: str | None = None
_STDIO_PUBLIC = {"FileObj", "Stdio", "BUF_SIZE", "parse_fmt", "format_parsed", "format_c"}


_COMPACT_LIBC_CACHE = None


def make_standalone(python_src: str, *, compact: bool = False) -> str:
    """Embed tree-shaken LibPy modules + cpyast/rt.py into a generated Python script."""
    from pathlib import Path
    import sys as _sys

    _repo_root = str(Path(__file__).resolve().parents[2])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from libpy.bundle import build_cpyast_prelude

    rt_src = Path(__file__).with_name("rt.py").read_text(encoding="utf-8")
    compact_fn = None
    if compact:
        from .compact import compact_python
        compact_fn = compact_python
    prelude = build_cpyast_prelude(python_src, rt_src, compact_fn=compact_fn)
    return prelude + python_src


def _parse_tu(
    source: str,
    filename: str,
    *,
    mlong: int,
    include_dirs: list[str] | None,
    defines: list[str] | None,
    undefs: list[str] | None,
) -> tuple[c_ast.FileAST, str]:
    pp = PP(mlong=mlong, includes=list(include_dirs or []))
    for d in defines or []:
        pp.define_cli(d)
    for u in undefs or []:
        pp.undef_cli(u)
    try:
        pre = preprocess(source, filename, pp)
    except PreprocessError as e:
        raise CError(str(e)) from e
    try:
        tree = c_parser.CParser().parse(pre, filename)
    except c_parser.ParseError as e:
        fixed = _insert_implicit_int(pre)
        if fixed == pre:
            raise CError(f"{filename}: error: {e}") from e
        try:
            tree = c_parser.CParser().parse(fixed, filename)
        except c_parser.ParseError:
            raise CError(f"{filename}: error: {e}") from e
        pre = fixed
    return tree, pre


def compile_files(
    units: list[tuple[str, str]],
    *,
    mlong: int = 64,
    include_dirs: list[str] | None = None,
    defines: list[str] | None = None,
    undefs: list[str] | None = None,
    trap: bool = False,
    asan: bool = True,
    float_eval: str = "float",
    standalone: bool = False,
    line_buffered: bool = False,
) -> Compiled:
    if len(units) == 1:
        compiled = compile_c(
            units[0][0],
            units[0][1],
            mlong=mlong,
            include_dirs=include_dirs,
            defines=defines,
            undefs=undefs,
            trap=trap,
            asan=asan,
            float_eval=float_eval,
            line_buffered=line_buffered,
        )
        if standalone:
            compiled = Compiled(
                python=make_standalone(compiled.python),
                module=compiled.module,
                preprocessed=compiled.preprocessed,
                main_py=compiled.main_py,
                main_params=compiled.main_params,
                functions=compiled.functions,
                static_functions=compiled.static_functions,
            )
        return compiled
    combined_ext: list = []
    pres: list[str] = []
    for tu_idx, (src_text, fn) in enumerate(units):
        tree, pre = _parse_tu(
            src_text,
            fn,
            mlong=mlong,
            include_dirs=include_dirs,
            defines=defines,
            undefs=undefs,
        )
        _mangle_tu_statics(tree, f"__tu{tu_idx}_")
        if tu_idx > 0:
            combined_ext.append(c_ast.Pragma("__cpyast_pack_reset"))
        combined_ext.extend(tree.ext)
        pres.append(pre)
    merged = c_ast.FileAST(combined_ext)
    comp = Compiler(mlong=mlong, trap=trap, asan=asan, float_eval=float_eval, line_buffered=line_buffered)
    comp.file = units[0][1]
    mod = comp.build(merged)
    try:
        text = ast.unparse(mod)
    except Exception as e:
        raise CError(f"internal: python ast unparse failed: {e}") from e
    py = _HEADER + text + "\n"
    if standalone:
        py = make_standalone(py)
    return Compiled(
        python=py,
        module=mod,
        preprocessed="\n".join(pres),
        main_py=comp.main_py,
        main_params=comp.main_params,
        functions=comp.fn_names,
        static_functions=set(comp.static_fns),
    )

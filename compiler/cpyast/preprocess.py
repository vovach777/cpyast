"""C99 preprocessor sufficient for the cpyast subset.

Object and function macros (including # and ## and __VA_ARGS__), #if/#ifdef
with integer constant expressions and defined(), #include of builtins and
quoted files, #error, #line, and the standard predefined macros.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from dataclasses import dataclass, field

from cpyast.headers import builtin_headers


class PreprocessError(Exception):
    def __init__(self, message: str, file: str, line: int):
        super().__init__(f"{file}:{line}:1: error: {message}")
        self.file = file
        self.line = line
        self.message = message


_TOKEN = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*"
    r"|0[xX][0-9A-Fa-f]+(?:[uUlL]+)?"
    r"|\d+\.\d*(?:[eE][+\-]?\d+)?[fFlL]?"
    r"|\.\d+(?:[eE][+\-]?\d+)?[fFlL]?"
    r"|\d+[eE][+\-]?\d+[fFlL]?"
    r"|\d+[uUlL]*"
    r"|'(?:\\.|[^\\'\n])*'"
    r"|L?\"(?:\\.|[^\\\"\n])*\""
    r"|##|&&|\|\||<<|>>|==|!=|<=|>=|\.\.\."
    r"|[+\-*/%&|^~!<>=?:;,()\[\]{}.#]"
    r"|[ \t]+"
    r"|.",
    re.S,
)


def _lex(s: str) -> list[str]:
    return _TOKEN.findall(s)


def _is_id(tok: str) -> bool:
    return bool(tok) and (tok[0].isalpha() or tok[0] == "_")


def _is_ws(tok: str) -> bool:
    return tok.strip() == "" and tok != ""


@dataclass
class Macro:
    name: str
    body: list[str]
    params: list[str] | None = None  # None = object-like
    variadic: bool = False


@dataclass
class PP:
    mlong: int = 64
    includes: list[str] = field(default_factory=list)
    defs: dict[str, Macro] = field(default_factory=dict)
    undefs: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.headers = builtin_headers(self.mlong)
        now = _dt.datetime.now()
        self.date = now.strftime("%b %d %Y").replace(" 0", "  ")
        # C requires the day padded with a space if < 10. strftime %d is zero-padded.
        self.date = now.strftime("%b ") + f"{now.day:2d}" + now.strftime(" %Y")
        self.time = now.strftime("%H:%M:%S")
        self._add_obj("__STDC__", "1")
        self._add_obj("__STDC_VERSION__", "199901L")
        self._add_obj("__DATE__", '"' + self.date + '"')
        self._add_obj("__TIME__", '"' + self.time + '"')
        self._add_obj("__CPYAST__", "1")

    def _add_obj(self, name: str, body: str) -> None:
        self.defs[name] = Macro(name, _lex(body) if body else [], None, False)

    def define_cli(self, spec: str) -> None:
        if "=" in spec:
            name, val = spec.split("=", 1)
        else:
            name, val = spec, "1"
        if not _is_id(name):
            raise PreprocessError(f"bad -D '{spec}'", "<cli>", 1)
        self.defs[name] = Macro(name, _lex(val) if val else [], None, False)
        self.undefs.discard(name)

    def undef_cli(self, name: str) -> None:
        self.defs.pop(name, None)
        self.undefs.add(name)


def _strip_comments(src: str) -> str:
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            out.append(" ")
            continue
        if c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 2
                    continue
                j += 1
            out.append(src[i : j + 1])
            i = j + 1
            continue
        if c == "'":
            j = i + 1
            while j < n and src[j] != "'":
                if src[j] == "\\":
                    j += 2
                    continue
                j += 1
            out.append(src[i : j + 1])
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _splice(src: str) -> str:
    return src.replace("\\\n", "")


def _directive(line: str) -> str | None:
    s = line.lstrip()
    if not s.startswith("#"):
        return None
    return s[1:].strip()


class State:
    def __init__(self, pp: PP, root_file: str):
        self.pp = pp
        self.out: list[str] = []
        self.cond: list[tuple[bool, bool, bool]] = []
        # (parent_emitting, this_taken, seen_else)
        self.stack_files: list[tuple[str, int]] = []
        self.root = root_file
        self.include_guard: set[tuple[str, str]] = set()

    def emitting(self) -> bool:
        return all(taken for _, taken, _ in self.cond) if self.cond else True

    def emit_line(self, text: str, file: str, line: int) -> None:
        esc = file.replace("\\", "\\\\").replace('"', '\\"')
        self.out.append(f'#line {line} "{esc}"')
        self.out.append(text)

    def error(self, msg: str, file: str, line: int) -> None:
        raise PreprocessError(msg, file, line)


def preprocess(src: str, filename: str, pp: PP) -> str:
    st = State(pp, filename)
    _include(st, src, filename, os.path.dirname(os.path.abspath(filename)) or ".")
    return "\n".join(st.out) + "\n"


def _include(st: State, src: str, filename: str, search_dir: str) -> None:
    text = _splice(_strip_comments(src))
    lines = text.split("\n")
    # drop a trailing empty from final newline without losing real blanks
    for lineno, line in enumerate(lines, 1):
        _one_line(st, line, filename, lineno, search_dir)


def _one_line(st: State, line: str, filename: str, lineno: int, search_dir: str) -> None:
    dire = _directive(line)
    if dire is None:
        if st.emitting():
            expanded = _expand_line(st, line, filename, lineno)
            if expanded.strip() != "":
                st.emit_line(expanded, filename, lineno)
        return
    head, _, rest = dire.partition(" ")
    # also split on tab
    if not head:
        return
    head = head.split("\t", 1)[0]
    if " " not in dire and "\t" not in dire:
        rest = ""
    else:
        rest = dire[len(head) :].strip()
    if head == "ifdef":
        name = rest.split()[0] if rest.split() else ""
        taken = name in st.pp.defs
        parent = st.emitting()
        st.cond.append((parent, taken if parent else False, False))
        return
    if head == "ifndef":
        name = rest.split()[0] if rest.split() else ""
        taken = name not in st.pp.defs
        parent = st.emitting()
        st.cond.append((parent, taken if parent else False, False))
        return
    if head == "if":
        parent = st.emitting()
        taken = _if_expr(st, rest, filename, lineno) if parent else False
        st.cond.append((parent, taken if parent else False, False))
        return
    if head == "elif":
        if not st.cond:
            st.error("#elif without #if", filename, lineno)
        parent, taken, seen = st.cond[-1]
        if seen:
            st.error("#elif after #else", filename, lineno)
        if not parent or taken:
            st.cond[-1] = (parent, False, False)
        else:
            ok = _if_expr(st, rest, filename, lineno)
            st.cond[-1] = (parent, ok, False)
        return
    if head == "else":
        if not st.cond:
            st.error("#else without #if", filename, lineno)
        parent, taken, seen = st.cond[-1]
        if seen:
            st.error("duplicate #else", filename, lineno)
        st.cond[-1] = (parent, (parent and not taken), True)
        return
    if head == "endif":
        if not st.cond:
            st.error("#endif without #if", filename, lineno)
        st.cond.pop()
        return
    if not st.emitting():
        return
    if head == "define":
        _do_define(st, rest, filename, lineno)
        return
    if head == "undef":
        name = rest.split()[0] if rest else ""
        st.pp.defs.pop(name, None)
        return
    if head == "include":
        _do_include(st, rest, filename, lineno, search_dir)
        return
    if head == "error":
        st.error(rest or "#error", filename, lineno)
    if head == "line":
        return
    if head == "pragma":
        return
    if head == "warning":
        return
    st.error(f"unsupported directive #{head}", filename, lineno)


def _do_define(st: State, rest: str, filename: str, lineno: int) -> None:
    toks = _lex(rest)
    toks = [t for t in toks if not _is_ws(t)]
    if not toks or not _is_id(toks[0]):
        st.error("bad #define", filename, lineno)
    name = toks[0]
    if len(toks) > 1 and toks[1] == "(":
        # function-like (no space before paren — we already stripped all ws,
        # which also accepts `#define F (` wrongly as function-like).
        # C requires the paren to be adjacent. Re-lex raw to check adjacency.
        raw = rest.lstrip()
        if not raw.startswith(name + "("):
            body = _lex(rest[len(name) :])
            st.pp.defs[name] = Macro(name, body, None, False)
            return
        params: list[str] = []
        variadic = False
        i = 2
        if i < len(toks) and toks[i] == ")":
            i += 1
        else:
            while i < len(toks):
                if toks[i] == "...":
                    variadic = True
                    params.append("__VA_ARGS__")
                    i += 1
                    if i >= len(toks) or toks[i] != ")":
                        st.error("expected ) after ...", filename, lineno)
                    i += 1
                    break
                if not _is_id(toks[i]):
                    st.error("bad macro parameter", filename, lineno)
                params.append(toks[i])
                i += 1
                if i < len(toks) and toks[i] == ",":
                    i += 1
                    continue
                if i < len(toks) and toks[i] == ")":
                    i += 1
                    break
                st.error("bad macro parameter list", filename, lineno)
        body = toks[i:]
        st.pp.defs[name] = Macro(name, body, params, variadic)
        return
    body = _lex(rest[len(name) :])
    st.pp.defs[name] = Macro(name, body, None, False)


def _do_include(st: State, rest: str, filename: str, lineno: int, search_dir: str) -> None:
    rest = rest.strip()
    # expand macros if not <...> or "..."
    if rest.startswith("<") and rest.endswith(">") and '"' not in rest:
        kind, name = "sys", rest[1:-1].strip()
    elif rest.startswith('"') and rest.endswith('"'):
        kind, name = "quote", rest[1:-1]
    else:
        expanded = _expand_tokens(st, _lex(rest), filename, lineno, set())
        text = "".join(expanded).strip()
        if text.startswith("<") and text.endswith(">"):
            kind, name = "sys", text[1:-1].strip()
        elif text.startswith('"') and text.endswith('"'):
            kind, name = "quote", text[1:-1]
        else:
            st.error(f"bad #include {rest}", filename, lineno)
            return
    paths: list[tuple[str, str]] = []
    if kind == "quote":
        paths.append((os.path.join(search_dir, name), search_dir))
        for inc in st.pp.includes:
            paths.append((os.path.join(inc, name), inc))
    else:
        for inc in st.pp.includes:
            paths.append((os.path.join(inc, name), inc))
    for path, base in paths:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                data = f.read()
            _include(st, data, path, os.path.dirname(path) or base)
            return
    base = os.path.basename(name)
    headers = st.pp.headers
    if name in headers or base in headers:
        body = headers.get(name) or headers[base]
        _include(st, body, f"<{base}>", search_dir)
        return
    st.error(f"{name}: No such file", filename, lineno)


def _expand_line(st: State, line: str, filename: str, lineno: int) -> str:
    toks = _expand_tokens(st, _lex(line), filename, lineno, set())
    return _join(toks)


def _join(toks: list[str]) -> str:
    out = []
    for i, t in enumerate(toks):
        if _is_ws(t):
            if out and not out[-1].endswith(" "):
                out.append(" ")
            continue
        if out and not out[-1].endswith(" ") and _need_space(out[-1], t):
            out.append(" ")
        out.append(t)
    return "".join(out).strip()


def _need_space(a: str, b: str) -> bool:
    if _is_id(a) and (_is_id(b) or b[0].isdigit()):
        return True
    if a[0].isdigit() and (_is_id(b) or b[0].isdigit()):
        return True
    return False


def _expand_tokens(st: State, toks: list[str], filename: str, lineno: int, disabled: set[str]) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(toks)
    while i < n:
        t = toks[i]
        if t in ("__FILE__",) and t not in disabled:
            out.append('"' + filename.replace("\\", "\\\\").replace('"', '\\"') + '"')
            i += 1
            continue
        if t == "__LINE__" and t not in disabled:
            out.append(str(lineno))
            i += 1
            continue
        mac = st.pp.defs.get(t) if _is_id(t) and t not in disabled else None
        if mac is None:
            out.append(t)
            i += 1
            continue
        if mac.params is None:
            repl = _expand_tokens(st, mac.body, filename, lineno, disabled | {t})
            out.extend(repl)
            i += 1
            continue
        j = i + 1
        while j < n and _is_ws(toks[j]):
            j += 1
        if j >= n or toks[j] != "(":
            out.append(t)
            i += 1
            continue
        args, j = _read_args(st, toks, j, filename, lineno)
        if mac.variadic:
            named = len(mac.params) - 1
            if len(args) < named:
                st.error(f"macro {t} wants at least {named} arguments", filename, lineno)
            fixed = args[:named]
            va = args[named:]
            # join variadic with commas
            merged: list[str] = []
            for k, a in enumerate(va):
                if k:
                    merged.append(",")
                merged.extend(a)
            fixed.append(merged)
            args = fixed
        elif len(args) != len(mac.params) and not (len(mac.params) == 0 and args == [[]]):
            if not (len(mac.params) == 0 and (args == [] or args == [[]])):
                st.error(
                    f"macro {t} wants {len(mac.params)} arguments, got {len(args)}",
                    filename,
                    lineno,
                )
            if len(mac.params) == 0:
                args = []
        subst = _substitute(mac, args)
        repl = _expand_tokens(st, subst, filename, lineno, disabled | {t})
        out.extend(repl)
        i = j
    return out


def _read_args(st: State, toks: list[str], i: int, filename: str, lineno: int) -> tuple[list[list[str]], int]:
    # i points at '('
    i += 1
    args: list[list[str]] = []
    cur: list[str] = []
    depth = 1
    if i < len(toks) and toks[i] == ")":
        return [], i + 1
    while i < len(toks):
        t = toks[i]
        if t == "(":
            depth += 1
            cur.append(t)
        elif t == ")":
            depth -= 1
            if depth == 0:
                args.append(cur)
                return args, i + 1
            cur.append(t)
        elif t == "," and depth == 1:
            args.append(cur)
            cur = []
        else:
            cur.append(t)
        i += 1
    st.error("unterminated macro call", filename, lineno)
    return args, i


def _substitute(mac: Macro, args: list[list[str]]) -> list[str]:
    params = mac.params or []
    pindex = {name: k for k, name in enumerate(params)}
    body = mac.body
    out: list[str] = []
    i = 0
    while i < len(body):
        t = body[i]
        # stringize
        if t == "#" and i + 1 < len(body) and body[i + 1] in pindex:
            arg = args[pindex[body[i + 1]]]
            text = _join(arg).replace("\\", "\\\\").replace('"', '\\"')
            out.append('"' + text + '"')
            i += 2
            continue
        # token paste
        if t == "##":
            i += 1
            continue
        if i + 1 < len(body) and body[i + 1] == "##":
            left = args[pindex[t]] if t in pindex else [t]
            i += 2
            if i < len(body):
                r = body[i]
                right = args[pindex[r]] if r in pindex else [r]
                i += 1
            else:
                right = []
            pasted = _paste(left, right)
            # more ## ?
            while i < len(body) and body[i] == "##":
                i += 1
                if i < len(body):
                    r = body[i]
                    right = args[pindex[r]] if r in pindex else [r]
                    i += 1
                    pasted = _paste(pasted, right)
            out.extend(pasted)
            continue
        if t in pindex:
            out.extend(args[pindex[t]])
        else:
            out.append(t)
        i += 1
    return out


def _paste(left: list[str], right: list[str]) -> list[str]:
    L = [t for t in left if not _is_ws(t)]
    R = [t for t in right if not _is_ws(t)]
    if not L:
        return R
    if not R:
        return L
    merged = L[-1] + R[0]
    return L[:-1] + [merged] + R[1:]


def _if_expr(st: State, expr: str, filename: str, lineno: int) -> bool:
    toks = _lex(expr)
    # defined(X) / defined X  before expansion
    cooked: list[str] = []
    i = 0
    while i < len(toks):
        if toks[i] == "defined":
            j = i + 1
            while j < len(toks) and _is_ws(toks[j]):
                j += 1
            if j < len(toks) and toks[j] == "(":
                j += 1
                while j < len(toks) and _is_ws(toks[j]):
                    j += 1
                name = toks[j] if j < len(toks) else ""
                j += 1
                while j < len(toks) and _is_ws(toks[j]):
                    j += 1
                if j < len(toks) and toks[j] == ")":
                    j += 1
                cooked.append("1" if name in st.pp.defs else "0")
                i = j
                continue
            name = toks[j] if j < len(toks) else ""
            cooked.append("1" if name in st.pp.defs else "0")
            i = j + 1
            continue
        cooked.append(toks[i])
        i += 1
    expanded = _expand_tokens(st, cooked, filename, lineno, set())
    # identifiers left → 0
    flat = []
    for t in expanded:
        if _is_ws(t):
            continue
        if _is_id(t):
            flat.append("0")
        else:
            flat.append(t)
    try:
        return _eval_cpp(flat, filename, lineno) != 0
    except PreprocessError:
        raise
    except Exception as e:
        raise PreprocessError(f"bad #if expression ({e})", filename, lineno)


def _eval_cpp(toks: list[str], filename: str, lineno: int) -> int:
    pos = 0

    def peek() -> str | None:
        return toks[pos] if pos < len(toks) else None

    def eat() -> str:
        nonlocal pos
        t = toks[pos]
        pos += 1
        return t

    def parse_or() -> int:
        v = parse_and()
        while peek() == "||":
            eat()
            r = parse_and()
            v = 1 if (v or r) else 0
        return v

    def parse_and() -> int:
        v = parse_bor()
        while peek() == "&&":
            eat()
            r = parse_bor()
            v = 1 if (v and r) else 0
        return v

    def parse_bor() -> int:
        v = parse_bxor()
        while peek() == "|":
            eat()
            v = v | parse_bxor()
        return v

    def parse_bxor() -> int:
        v = parse_band()
        while peek() == "^":
            eat()
            v = v ^ parse_band()
        return v

    def parse_band() -> int:
        v = parse_eq()
        while peek() == "&":
            eat()
            v = v & parse_eq()
        return v

    def parse_eq() -> int:
        v = parse_rel()
        while peek() in ("==", "!="):
            op = eat()
            r = parse_rel()
            v = int(v == r) if op == "==" else int(v != r)
        return v

    def parse_rel() -> int:
        v = parse_shift()
        while peek() in ("<", ">", "<=", ">="):
            op = eat()
            r = parse_shift()
            v = int({"<": v < r, ">": v > r, "<=": v <= r, ">=": v >= r}[op])
        return v

    def parse_shift() -> int:
        v = parse_add()
        while peek() in ("<<", ">>"):
            op = eat()
            r = parse_add()
            if r < 0:
                raise PreprocessError("negative shift in #if", filename, lineno)
            v = (v << r) if op == "<<" else (v >> r)
        return v

    def parse_add() -> int:
        v = parse_mul()
        while peek() in ("+", "-"):
            op = eat()
            r = parse_mul()
            v = v + r if op == "+" else v - r
        return v

    def parse_mul() -> int:
        v = parse_unary()
        while peek() in ("*", "/", "%"):
            op = eat()
            r = parse_unary()
            if op == "*":
                v = v * r
            elif r == 0:
                raise PreprocessError("division by zero in #if", filename, lineno)
            elif op == "/":
                v = int(v / r) if False else _cdiv(v, r)
            else:
                v = _cmod(v, r)
        return v

    def parse_unary() -> int:
        if peek() in ("+", "-", "~", "!"):
            op = eat()
            v = parse_unary()
            if op == "+":
                return v
            if op == "-":
                return -v
            if op == "~":
                return ~v
            return 0 if v else 1
        return parse_prim()

    def parse_prim() -> int:
        t = peek()
        if t is None:
            raise PreprocessError("empty #if expression", filename, lineno)
        if t == "(":
            eat()
            v = parse_or()
            # ternary can be here too — handled below by wrapping
            if peek() == ")":
                eat()
                return v
            raise PreprocessError("unbalanced ')' in #if", filename, lineno)
        eat()
        return _cpp_number(t)

    # ternary sits above or, but binds loosely. Re-parse with a wrapper.
    def parse_ternary() -> int:
        v = parse_or()
        if peek() == "?":
            eat()
            a = parse_ternary()
            if peek() != ":":
                raise PreprocessError("expected : in #if", filename, lineno)
            eat()
            b = parse_ternary()
            return a if v else b
        return v

    val = parse_ternary()
    if pos != len(toks):
        raise PreprocessError("trailing tokens in #if", filename, lineno)
    return val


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


def _cpp_number(tok: str) -> int:
    s = tok
    # strip suffixes
    i = len(s)
    while i > 0 and s[i - 1] in "uUlL":
        i -= 1
    num = s[:i] or "0"
    try:
        return int(num, 0)
    except ValueError:
        return 0

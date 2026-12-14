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


class _NeedMore(Exception):
    """A function-like macro still needs tokens from the next line."""


_TOKEN = re.compile(
    r"(?:[A-Za-z_$]|[^\x00-\x7F])(?:[A-Za-z0-9_$]|[^\x00-\x7F])*"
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
    if not tok:
        return False
    c = tok[0]
    return c.isalpha() or c == "_" or c == "$" or ord(c) > 127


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
        for name in ("unix", "__unix__", "linux", "__linux__", "__x86_64__"):
            self._add_obj(name, "1")

    def _add_obj(self, name: str, body: str) -> None:
        self.defs[name] = Macro(name, _lex(body) if body else [], None, False)

    def define_cli(self, spec: str) -> None:
        if "=" in spec:
            name, val = spec.split("=", 1)
        else:
            name, val = spec, "1"
        if "(" in name and name.endswith(")") and _is_id(name[:name.index("(")]):
            # -D'NAME(args)=body' as gcc: a function-like macro
            pp = self

            class _St:
                def __init__(self):
                    self.pp = pp

                def error(self, msg, fn, ln):
                    raise PreprocessError(f"bad -D '{spec}': {msg}", "<cli>", 1)

            _do_define(_St(), name + " " + val, "<cli>", 1)
            self.undefs.discard(name[:name.index("(")])
            return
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


def _directive_parts(dire: str) -> tuple[str, str]:
    i = 0
    n = len(dire)
    while i < n and dire[i] in " \t":
        i += 1
    j = i
    while j < n and (dire[j].isalnum() or dire[j] == "_"):
        j += 1
    return dire[i:j], dire[j:].strip()


def _is_directive_raw(line: str) -> bool:
    return line.lstrip(" \t").startswith("#")


def _unclosed_comment(line: str) -> bool:
    i = 0
    n = len(line)
    open_c = False
    while i < n:
        if not open_c and line[i] in "\"'":
            q = line[i]
            i += 1
            while i < n and line[i] != q:
                if line[i] == "\\":
                    i += 2
                    continue
                i += 1
            i += 1
            continue
        if not open_c and line[i : i + 2] == "/*":
            open_c = True
            i += 2
            continue
        if open_c and line[i : i + 2] == "*/":
            open_c = False
            i += 2
            continue
        i += 1
    return open_c


class State:
    def __init__(self, pp: PP, root_file: str):
        self.pp = pp
        self.out: list[str] = []
        self.cond: list[tuple[bool, bool, bool, bool]] = []
        # (parent_was_emitting, this_branch_active, some_branch_taken, seen_else)
        self.stack_files: list[tuple[str, int]] = []
        self.root = root_file
        self.include_guard: set[tuple[str, str]] = set()
        self.keep_lines = True

    def emitting(self) -> bool:
        return all(active for _, active, _, _ in self.cond) if self.cond else True

    def emit_line(self, text: str, file: str, line: int) -> None:
        if self.keep_lines:
            esc = file.replace("\\", "\\\\").replace('"', '\\"')
            self.out.append(f'#line {line} "{esc}"')
        self.out.append(text)

    def error(self, msg: str, file: str, line: int) -> None:
        raise PreprocessError(msg, file, line)


def preprocess(src: str, filename: str, pp: PP, keep_lines: bool = True) -> str:
    st = State(pp, filename)
    st.keep_lines = keep_lines
    _include(st, src, filename, os.path.dirname(os.path.abspath(filename)) or ".")
    return "\n".join(st.out) + "\n"


def _include(st: State, src: str, filename: str, search_dir: str) -> None:
    raw = _splice(src)
    stripped = _strip_comments(raw)
    raw_lines = raw.split("\n")
    lines = stripped.split("\n")
    if len(raw_lines) != len(lines):
        raw_lines = lines
    logical: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        if i < len(raw_lines) and _is_directive_raw(raw_lines[i]) and _unclosed_comment(raw_lines[i]):
            j = i
            buf_r = raw_lines[i]
            parts = [lines[i]]
            while _unclosed_comment(buf_r) and j + 1 < len(raw_lines):
                j += 1
                buf_r += "\n" + raw_lines[j]
                parts.append(lines[j])
            logical.append((i + 1, " ".join(parts)))
            i = j + 1
            continue
        logical.append((i + 1, lines[i]))
        i += 1
    idx = 0
    while idx < len(logical):
        lineno, line = logical[idx]
        if _directive(line) is None:
            if not st.emitting():
                idx += 1
                continue
            buf = [line]
            start = lineno
            while True:
                try:
                    expanded = _expand_line(st, "\n".join(buf), filename, start, final=False)
                    break
                except _NeedMore:
                    nxt = idx + 1
                    if nxt >= len(logical) or _directive(logical[nxt][1]) is not None:
                        expanded = _expand_line(st, "\n".join(buf), filename, start, final=True)
                        break
                    idx = nxt
                    buf.append(logical[idx][1])
            if expanded.strip() != "":
                st.emit_line(expanded, filename, start)
            idx += 1
            continue
        _one_line(st, line, filename, lineno, search_dir)
        idx += 1


def _one_line(st: State, line: str, filename: str, lineno: int, search_dir: str) -> None:
    dire = _directive(line)
    if dire is None:
        if st.emitting():
            expanded = _expand_line(st, line, filename, lineno)
            if expanded.strip() != "":
                st.emit_line(expanded, filename, lineno)
        return
    head, rest = _directive_parts(dire)
    if not head:
        return
    if head == "ifdef":
        name = rest.split()[0] if rest.split() else ""
        parent = st.emitting()
        active = parent and name in st.pp.defs
        st.cond.append((parent, active, active, False))
        return
    if head == "ifndef":
        name = rest.split()[0] if rest.split() else ""
        parent = st.emitting()
        active = parent and name not in st.pp.defs
        st.cond.append((parent, active, active, False))
        return
    if head == "if":
        parent = st.emitting()
        active = _if_expr(st, rest, filename, lineno) if parent else False
        st.cond.append((parent, active, active, False))
        return
    if head == "elif":
        if not st.cond:
            st.error("#elif without #if", filename, lineno)
        parent, active, decided, seen = st.cond[-1]
        if seen:
            st.error("#elif after #else", filename, lineno)
        if not parent or decided:
            st.cond[-1] = (parent, False, decided, False)
        else:
            ok = _if_expr(st, rest, filename, lineno)
            st.cond[-1] = (parent, ok, ok, False)
        return
    if head == "else":
        if not st.cond:
            st.error("#else without #if", filename, lineno)
        parent, active, decided, seen = st.cond[-1]
        if seen:
            st.error("duplicate #else", filename, lineno)
        st.cond[-1] = (parent, parent and not decided, True, True)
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
        s = rest.strip()
        if s.startswith("pack") and (len(s) == 4 or s[4] in " 	("):
            st.emit_line(f"#pragma {s}", filename, lineno)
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
        expanded = _expand_tokens(st, _lex(rest), filename, lineno)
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


def _expand_line(st: State, line: str, filename: str, lineno: int, final: bool = True) -> str:
    toks = _expand_tokens(st, _lex(line), filename, lineno, final=final)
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


def _protected(mac: Macro) -> set[str]:
    body = mac.body
    prot: set[str] = set()
    for i, t in enumerate(body):
        if t == "#" and i + 1 < len(body):
            prot.add(body[i + 1])
        elif t == "##":
            if i > 0:
                prot.add(body[i - 1])
            if i + 1 < len(body):
                prot.add(body[i + 1])
    return prot


_PAINT = "\x01"   # prefix of a macro name that may not expand any more ("painted blue")


def _expand_tokens(
    st: State,
    toks: list[str],
    filename: str,
    lineno: int,
    final: bool = True,
    disabled: set[str] | None = None,
) -> list[str]:
    out = _expand_painted(st, toks, filename, lineno, final, disabled)
    return [x[1:] if x[:1] == _PAINT else x for x in out]


def _expand_painted(
    st: State,
    toks: list[str],
    filename: str,
    lineno: int,
    final: bool = True,
    disabled: set[str] | None = None,
) -> list[str]:
    """Expansion with painted tokens kept: a name blocked by its hide set stays
    blocked through argument substitution and rescans (C 6.10.3.4p2)."""
    paint = disabled or set()
    hides = [set(paint) for _ in toks]
    i = 0
    out: list[str] = []
    while i < len(toks):
        t = toks[i]
        hide = hides[i]
        if t == "__FILE__" and t not in hide:
            out.append('"' + filename.replace("\\", "\\\\").replace('"', '\\"') + '"')
            i += 1
            continue
        if t == "__LINE__" and t not in hide:
            out.append(str(lineno))
            i += 1
            continue
        mac = st.pp.defs.get(t) if _is_id(t) and t not in hide else None
        if mac is None:
            out.append(_PAINT + t if _is_id(t) and t in hide and t in st.pp.defs else t)
            i += 1
            continue
        if mac.params is None:
            repl = mac.body
            toks = list(repl) + toks[i + 1 :]
            hides = [hide | {t} for _ in repl] + hides[i + 1 :]
            i = 0
            continue
        j = i + 1
        while j < len(toks) and _is_ws(toks[j]):
            j += 1
        if j >= len(toks):
            if not final:
                raise _NeedMore()
            out.append(t)
            i += 1
            continue
        if toks[j] != "(":
            out.append(t)
            i += 1
            continue
        lp = j
        try:
            args, j = _read_args(st, toks, j, filename, lineno)
        except _NeedMore:
            if final:
                st.error("unterminated macro call", filename, lineno)
            raise
        if mac.variadic:
            named = len(mac.params) - 1
            if len(args) < named:
                st.error(f"macro {t} wants at least {named} arguments", filename, lineno)
            fixed = args[:named]
            va = args[named:]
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
        prot = _protected(mac)
        # Prosser: arguments keep their own hide sets (here: what all tokens of the
        # call share), the result is painted with HS(name) & HS(')') | {name} --
        # not the name's whole hide set, or F(G(x)) inside G's expansion breaks
        arg_hide = set.intersection(*hides[lp:j]) if j > lp else set(hide)
        res_hide = (hide & hides[j - 1]) | {t}
        exp_args: list[list[str]] = []
        for ai, arg in enumerate(args):
            pname = mac.params[ai] if mac.params and ai < len(mac.params) else ""
            if pname in prot:
                exp_args.append(arg)
            else:
                exp_args.append(
                    _expand_painted(st, arg, filename, lineno, final=True, disabled=arg_hide)
                )
        subst = _substitute(mac, exp_args)
        toks = subst + toks[j:]
        hides = [set(res_hide) for _ in subst] + hides[j:]
        i = 0
    return out


def _read_args(st: State, toks: list[str], i: int, filename: str, lineno: int) -> tuple[list[list[str]], int]:
    # i points at '('
    i += 1
    args: list[list[str]] = []
    cur: list[str] = []
    depth = 1
    if i < len(toks) and toks[i] == ")":
        return [[]], i + 1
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
    raise _NeedMore()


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
    expanded = _expand_tokens(st, cooked, filename, lineno)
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
            v = parse_ternary()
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


def _char_const(tok: str) -> int:
    body = tok[1:-1]
    if not body:
        return 0
    if body[0] != "\\":
        return ord(body[0])
    esc = body[1:]
    named = {"n": 10, "t": 9, "r": 13, "0": 0, "\\": 92, "'": 39, '"': 34, "a": 7, "b": 8, "f": 12, "v": 11}
    if esc in named:
        return named[esc]
    if esc[:1] in "xX":
        try:
            return int(esc[1:], 16)
        except ValueError:
            return 0
    if esc.isdigit():
        try:
            return int(esc, 8)
        except ValueError:
            return 0
    return ord(esc[-1]) if esc else 0


def _cpp_number(tok: str) -> int:
    if len(tok) >= 3 and tok[0] == "'" and tok[-1] == "'":
        return _char_const(tok)
    s = tok
    # strip suffixes
    i = len(s)
    while i > 0 and s[i - 1] in "uUlL":
        i -= 1
    num = s[:i] or "0"
    try:
        if len(num) > 1 and num[0] == "0" and num[1].isdigit():
            return int(num, 8)      # C octal in #if: 010 == 8
        return int(num, 0)
    except ValueError:
        return 0

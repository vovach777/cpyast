"""LibPy single-file tree-shaker and bundler.

Given a generated Python program (or an explicit set of required C symbols),
extracts ONLY the reachable AST definitions from `libpy/{stdio,libc,libm,alloc}`
so single-file deliverables stay small (well under sandbox size limits).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_LIBPY_DIR = Path(__file__).resolve().parent


def _drop_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def _collect_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.add(sub.attr)
    return names


def _collect_self_attrs(fn: ast.FunctionDef) -> set[str]:
    attrs: set[str] = set()
    for sub in ast.walk(fn):
        if (
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id == "self"
        ):
            attrs.add(sub.attr)
    return attrs


def shake_module(
    source: str,
    keep_top: set[str] | None = None,
    *,
    class_methods: dict[str, set[str]] | None = None,
    strip_docstrings: bool = True,
) -> str:
    """Tree-shake a Python module to only definitions reachable from `keep_top`."""
    tree = ast.parse(source)
    body = _drop_docstring(tree.body) if strip_docstrings else list(tree.body)

    # First trim class methods if requested
    if class_methods:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef) and stmt.name in class_methods:
                wanted = set(class_methods[stmt.name]) | {"__init__"}
                meth_map: dict[str, ast.FunctionDef] = {}
                alias: dict[str, str] = {}      # class-level "strtof = strtod"
                for item in stmt.body:
                    if isinstance(item, ast.FunctionDef):
                        meth_map[item.name] = item
                    elif (isinstance(item, ast.Assign) and len(item.targets) == 1
                          and isinstance(item.targets[0], ast.Name) and isinstance(item.value, ast.Name)):
                        alias[item.targets[0].id] = item.value.id
                # Transitive closure over self.<method> and aliases
                queue = list(wanted)
                while queue:
                    mname = queue.pop()
                    src = alias.get(mname)
                    if src is not None and src not in wanted:
                        wanted.add(src)
                        queue.append(src)
                    fn = meth_map.get(mname)
                    if fn is None:
                        continue
                    for attr in _collect_self_attrs(fn):
                        if attr in meth_map and attr not in wanted:
                            wanted.add(attr)
                            queue.append(attr)
                new_cls_body: list[ast.stmt] = []
                for item in stmt.body:
                    if isinstance(item, ast.FunctionDef):
                        if item.name in wanted:
                            if strip_docstrings:
                                item.body = _drop_docstring(item.body) or [ast.Pass()]
                            new_cls_body.append(item)
                    elif strip_docstrings and isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
                        continue
                    elif (isinstance(item, ast.Assign) and len(item.targets) == 1
                          and isinstance(item.targets[0], ast.Name) and item.targets[0].id in alias):
                        if item.targets[0].id in wanted:      # alias of an unused method goes too
                            new_cls_body.append(item)
                    else:
                        new_cls_body.append(item)
                stmt.body = new_cls_body or [ast.Pass()]

    if keep_top is None:
        if strip_docstrings:
            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
                    stmt.body = _drop_docstring(stmt.body) or [ast.Pass()]
                    if isinstance(stmt, ast.ClassDef):
                        for item in stmt.body:
                            if isinstance(item, ast.FunctionDef):
                                item.body = _drop_docstring(item.body) or [ast.Pass()]
        out_mod = ast.Module(body=body, type_ignores=[])
        ast.fix_missing_locations(out_mod)
        return ast.unparse(out_mod) + "\n"

    # Index top-level definitions by name
    defs_by_name: dict[str, list[int]] = {}
    import_idxs: set[int] = set()
    for idx, stmt in enumerate(body):
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            import_idxs.add(idx)
            for alias in stmt.names:
                asname = alias.asname or alias.name.split(".")[0]
                defs_by_name.setdefault(asname, []).append(idx)
        elif isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
            defs_by_name.setdefault(stmt.name, []).append(idx)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    defs_by_name.setdefault(tgt.id, []).append(idx)
                elif isinstance(tgt, (ast.Tuple, ast.List)):
                    for el in tgt.elts:
                        if isinstance(el, ast.Name):
                            defs_by_name.setdefault(el.id, []).append(idx)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            defs_by_name.setdefault(stmt.target.id, []).append(idx)

    kept_idxs: set[int] = set()
    queue_names = list(keep_top)
    seen_names: set[str] = set()
    while queue_names:
        name = queue_names.pop()
        if name in seen_names:
            continue
        seen_names.add(name)
        for idx in defs_by_name.get(name, ()):
            if idx not in kept_idxs:
                kept_idxs.add(idx)
                for ref in _collect_names(body[idx]):
                    if ref in defs_by_name and ref not in seen_names:
                        queue_names.append(ref)

    # Always keep `from __future__ import ...` if present
    for idx in import_idxs:
        st = body[idx]
        if isinstance(st, ast.ImportFrom) and st.module == "__future__":
            kept_idxs.add(idx)

    new_body: list[ast.stmt] = []
    for idx, stmt in enumerate(body):
        if idx not in kept_idxs:
            continue
        if strip_docstrings and isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
            stmt.body = _drop_docstring(stmt.body) or [ast.Pass()]
            if isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, ast.FunctionDef):
                        item.body = _drop_docstring(item.body) or [ast.Pass()]
        new_body.append(stmt)

    out_mod = ast.Module(body=new_body, type_ignores=[])
    ast.fix_missing_locations(out_mod)
    return ast.unparse(out_mod) + "\n"


def load_module_source(name: str) -> str:
    return (_LIBPY_DIR / f"{name}.py").read_text(encoding="utf-8")


def extract_stdio_fmt() -> str:
    """Extract only the printf formatter core from libpy/stdio.py."""
    return shake_module(
        load_module_source("stdio"),
        keep_top={"format_c", "format_parsed", "parse_fmt"},
    )


def extract_stdio_full(*, methods: set[str] | None = None) -> str:
    """Extract Stdio (all or selected methods) from libpy/stdio.py."""
    cm = {"Stdio": methods} if methods is not None else None
    return shake_module(
        load_module_source("stdio"),
        keep_top={"Stdio", "FileObj", "BUF_SIZE", "format_c", "format_parsed", "parse_fmt"},
        class_methods=cm,
    )


def extract_libc_subset(methods: set[str]) -> str:
    """Extract only the used Libc methods from libpy/libc.py."""
    if not methods:
        return ""
    return shake_module(
        load_module_source("libc"),
        keep_top={"Libc", "CLOCKS_PER_SEC", "TM_SIZE"},
        class_methods={"Libc": set(methods)},
    )


def extract_libm_subset(funcs: set[str], *, include_class: bool = False) -> str:
    """Extract only the used math functions from libpy/libm.py."""
    if not funcs:
        return ""
    keep = set(funcs) | {"EDOM", "ERANGE"}
    cm = None
    if include_class:
        keep.add("Libm")
        cm = {"Libm": set(funcs)}
    return shake_module(load_module_source("libm"), keep_top=keep, class_methods=cm)


def extract_alloc() -> str:
    """Extract TLSFHeap from libpy/alloc.py."""
    return shake_module(load_module_source("alloc"), keep_top={"TLSFHeap"})


_RE_LC = re.compile(r"\.lc_([A-Za-z0-9_]+)\b")
_RE_LIBM = re.compile(r"\.m_([A-Za-z0-9_]+)\b")
_RE_ALLOC = re.compile(r"\.(?:malloc|calloc|realloc|free)\b")
_RE_STDIO = re.compile(
    r"\.(?:printf|printf_p|fprintf|fprintf_p|sprintf|snprintf|vprintf|vfprintf|vsprintf|vsnprintf|"
    r"puts|fputs|putchar|putc|fputc|getchar|getc|fgetc|ungetc|fgets|fread|fwrite|fopen|fclose|"
    r"fflush|feof|ferror|clearerr|fseek|ftell|rewind|setvbuf|setbuf|setlinebuf|"
    r"write_stdout_lit|write_lit|format|stdin|stdout|stderr|close_files|flush_all)\b"
)


def detect_cpyast_usage(python_src: str) -> dict[str, object]:
    """Detect which LibPy subsystems and methods a cpyast-generated script uses."""
    lc_methods = set(_RE_LC.findall(python_src))
    libm_funcs = set(_RE_LIBM.findall(python_src))
    need_alloc = bool(_RE_ALLOC.search(python_src)) or bool(lc_methods)
    need_stdio = bool(_RE_STDIO.search(python_src)) or bool(lc_methods)
    return {
        "stdio": need_stdio,
        "libc": lc_methods,
        "libm": libm_funcs,
        "alloc": need_alloc,
    }


def build_cpyast_prelude(
    python_src: str,
    rt_src: str,
    *,
    compact_fn=None,
) -> str:
    """Build a tree-shaken standalone prelude embedding only used libpy modules + cpyast.rt."""
    usage = detect_cpyast_usage(python_src)
    parts: list[tuple[str, str]] = []

    if usage["alloc"]:
        src = extract_alloc()
        if compact_fn:
            src = compact_fn(src, preserve_globals={"TLSFHeap"}, is_runtime=True)
        parts.append(("libpy.alloc", src))

    if usage["libm"]:
        funcs = set(usage["libm"])  # type: ignore[arg-type]
        src = extract_libm_subset(funcs, include_class=True)
        if compact_fn:
            src = compact_fn(src, preserve_globals=funcs | {"Libm", "EDOM", "ERANGE"}, is_runtime=True)
        parts.append(("libpy.libm", src))

    if usage["stdio"]:
        src = extract_stdio_full()
        if compact_fn:
            src = compact_fn(
                src,
                preserve_globals={"BUF_SIZE", "FileObj", "Stdio", "format_c", "format_parsed", "parse_fmt"},
                is_runtime=True,
            )
        parts.append(("libpy.stdio", src))

    if usage["libc"]:
        lc_set = set(usage["libc"])  # type: ignore[arg-type]
        src = extract_libc_subset(lc_set)
        if compact_fn:
            src = compact_fn(src, preserve_globals={"Libc", "CLOCKS_PER_SEC", "TM_SIZE"}, is_runtime=True)
        parts.append(("libpy.libc", src))

    if compact_fn:
        rt_code = compact_fn(rt_src, is_runtime=True)
        lines = [
            "import sys as _s,types as _t",
            "if'libpy'not in _s.modules:_s.modules['libpy']=_t.ModuleType('libpy')",
        ]
        for mod_name, mod_src in parts:
            sub = mod_name.split(".", 1)[1]
            lines.append(
                f"if'{mod_name}'not in _s.modules:"
                f"_m=_t.ModuleType('{mod_name}');"
                f"exec(compile({mod_src!r},'<{mod_name}>','exec'),_m.__dict__);"
                f"setattr(_s.modules['libpy'],'{sub}',_m);_s.modules['{mod_name}']=_m"
            )
        lines.append(
            "if'cpyast.rt'not in _s.modules:"
            "_m=_t.ModuleType('cpyast.rt');"
            f"exec(compile({rt_code!r},'<cpyast.rt>','exec'),_m.__dict__);"
            "_s.modules['cpyast.rt']=_m"
        )
        lines.append("del _s,_t\n")
        return "\n".join(lines)

    lines = [
        "# standalone bundle generated with LibPy (tree-shaken)",
        "import sys as _st_sys, types as _st_types",
        'if "libpy" not in _st_sys.modules:',
        '    _st_sys.modules["libpy"] = _st_types.ModuleType("libpy")',
    ]
    for mod_name, mod_src in parts:
        sub = mod_name.split(".", 1)[1]
        lines.append(f'if "{mod_name}" not in _st_sys.modules:')
        lines.append(f'    _st_m = _st_types.ModuleType("{mod_name}")')
        lines.append(f"    exec(compile({mod_src!r}, '<{mod_name}>', 'exec'), _st_m.__dict__)")
        lines.append(f'    setattr(_st_sys.modules["libpy"], "{sub}", _st_m)')
        lines.append(f'    _st_sys.modules["{mod_name}"] = _st_m')
    lines.append('if "cpyast.rt" not in _st_sys.modules:')
    lines.append('    _st_mod = _st_types.ModuleType("cpyast.rt")')
    lines.append(f"    exec(compile({rt_src!r}, '<cpyast.rt>', 'exec'), _st_mod.__dict__)")
    lines.append('    _st_sys.modules["cpyast.rt"] = _st_mod')
    lines.append("del _st_sys, _st_types\n\n")
    return "\n".join(lines)

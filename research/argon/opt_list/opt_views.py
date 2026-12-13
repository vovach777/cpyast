#!/usr/bin/env python3
"""Typed memoryview hoisting and allocation-aware reloading pass for cpyast `--no-asan`.

What it does
------------
Operates on flat-ABI (`any-cpython-any-f64`, `--no-asan`) Python AST produced by
`cpyast` (either directly or after `opt_list.py`):
1. Computes the transitive set of potentially allocating functions across the
   whole module call graph (any function calling `_rt.malloc`, `_rt.calloc`,
   `_rt.realloc`, `_rt.arr`, `_rt.slot`, `_rt.cstr`, I/O allocators, or indirect
   calls). Pure libc helpers (`memcpy`, `strlen`, etc.) and non-allocating user
   functions do not trigger reloads.
2. For each loop (`for` / `while`), finds loop-invariant base pointers accessed
   via typed `_u*` / `_p*` helpers (`b, h, H, i, I, q, Q, f, d` — 128-bit types
   stay on `struct`) and hoists the view selection + base index into the loop
   preamble:
       _vb = base >> sh
       _vr = _Vi[base & (sz - 1)]
       _vw = _VI[base & (sz - 1)]
   Inside the loop:
       _ui(_H, base + i * 4)[0]      -> _vr[_vb + i]
       _pi(_H, base + i * 4, val)    -> _vw[_vb + i] = val & 0xFFFFFFFF
       _pf(_H, base + i * 4, val)    -> _vw[_vb + i] = val
3. Inserts view reloads (`_vr = _Vi[base & (sz - 1)]`) immediately after any
   statement inside the loop that may allocate (and thus grow `HEAP` via
   `release() -> extend(bytes(d)) -> rebuild`). If a statement contains both an
   allocating call and a typed access, that single access stays on `struct`
   while the reload refreshes views for subsequent statements.
4. On big-endian hosts (`sys.byteorder != 'little'`), leaves `struct` untouched.

Why a separate composable pass (alongside `opt_list.py`)
--------------------------------------------------------
- Keeps `compile.py` uniform and simple (single flat ABI codegen).
- Has full-module AST visibility for transitive call-graph allocation analysis.
- Composes cleanly with `opt_list.py` (`flat`, `+view`, `+opt_list`, `+both`):
  buffers promoted to native `list` by `opt_list.py` no longer have `_u*`/`_p*`
  calls, while remaining flat-HEAP buffers get hoisted typed views.

How to run
----------
    python3 opt_views.py <input_noasan.py> <output_views.py>
"""
from __future__ import annotations
import ast
import sys

# Read helper -> (registry global name, elem_size, log2_size)
READ_VIEWS: dict[str, tuple[str, int, int]] = {
    "_ub": ("_Vb", 1, 0),
    "_uh": ("_Vh", 2, 1),
    "_uH": ("_VH", 2, 1),
    "_ui": ("_Vi", 4, 2),
    "_uI": ("_VI", 4, 2),
    "_uq": ("_Vq", 8, 3),
    "_uQ": ("_VQ", 8, 3),
    "_uf": ("_Vf", 4, 2),
    "_uF": ("_Vd", 8, 3),
}

# Write helper -> (unsigned/float registry global name, elem_size, log2_size, mask_or_None)
WRITE_VIEWS: dict[str, tuple[str, int, int, int | None]] = {
    "_pb": ("_VB", 1, 0, 0xFF),
    "_ph": ("_VH", 2, 1, 0xFFFF),
    "_pH": ("_VH", 2, 1, 0xFFFF),
    "_pi": ("_VI", 4, 2, 0xFFFFFFFF),
    "_pI": ("_VI", 4, 2, 0xFFFFFFFF),
    "_pq": ("_VQ", 8, 3, 0xFFFFFFFFFFFFFFFF),
    "_pQ": ("_VQ", 8, 3, 0xFFFFFFFFFFFFFFFF),
    "_pf": ("_Vf", 4, 2, None),
    "_pF": ("_Vd", 8, 3, None),
}

PURE_RT_METHODS: frozenset[str] = frozenset({
    "memcpy", "memmove", "memset", "memcmp",
    "strlen", "strcmp", "strncmp", "strchr", "strrchr", "strstr",
    "strcpy", "strncpy", "strcat", "strncat",
    "at", "fail", "to_u", "to_s", "settle", "wrap_s", "land_s", "narrow_s", "fit_s",
    "add", "sub", "mul", "div", "mod", "neg", "bnot", "band", "bor", "bxor", "cdiv", "cmod",
    "shl", "shr", "f32", "f64", "fadd", "fsub", "fmul", "fdiv", "fcmp",
    "psub", "pcmp", "free", "bf_rd", "bf_wr",
    "fgetc", "fputc", "getchar", "putchar", "fflush", "setvbuf", "setbuf", "setlinebuf", "fseek", "ftell", "rewind",
    "feof", "ferror", "clearerr", "fclose", "exit", "cexit", "ungetc", "set_line_buffered",
    "printf", "fprintf", "sprintf", "snprintf", "printf_p", "fprintf_p", "sprintf_p", "snprintf_p",
    "puts", "puts_lit", "fputs", "fputs_lit", "write_stdout_lit", "write_lit", "fread", "fwrite", "fgets",
    "abs", "labs", "llabs",
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2",
    "sinh", "cosh", "tanh", "sqrt", "pow", "exp", "log", "log10",
    "floor", "ceil", "fabs", "fmod", "hypot", "ldexp", "frexp", "cbrt",
    "isnan", "isinf", "isfinite",
    "m_sin", "m_cos", "m_tan", "m_asin", "m_acos", "m_atan", "m_atan2",
    "m_sinh", "m_cosh", "m_tanh", "m_sqrt", "m_pow", "m_exp", "m_log", "m_log10",
    "m_floor", "m_ceil", "m_fabs", "m_fmod", "m_hypot", "m_ldexp", "m_frexp", "m_cbrt",
    "m_isnan", "m_isinf", "m_isfinite",
    "isspace", "isdigit", "isalpha", "isalnum", "isupper", "islower",
    "toupper", "tolower", "atoi", "atol", "strtol", "strtod", "rand", "srand",
})

PURE_BUILTINS: frozenset[str] = frozenset({
    "_ub", "_pb", "_uh", "_ph", "_uH", "_pH", "_ui", "_pi", "_uI", "_pI",
    "_uq", "_pq", "_uQ", "_pQ", "_uf", "_pf", "_uF", "_pF",
    "int", "float", "len", "range", "min", "max", "abs", "bool", "ord", "chr",
    "isinstance", "str", "bytes", "bytearray",
})


def _split_scaled(addr: ast.expr, es: int) -> tuple[str, ast.expr] | None:
    if isinstance(addr, ast.Name):
        return addr.id, ast.Constant(0)
    if isinstance(addr, ast.BinOp) and isinstance(addr.op, ast.Add) and isinstance(addr.left, ast.Name):
        r = addr.right
        if es == 1:
            return addr.left.id, r
        if isinstance(r, ast.BinOp) and isinstance(r.op, ast.Mult):
            if isinstance(r.right, ast.Constant) and r.right.value == es:
                return addr.left.id, r.left
            if isinstance(r.left, ast.Constant) and r.left.value == es:
                return addr.left.id, r.right
        if isinstance(r, ast.Constant) and isinstance(r.value, int) and r.value % es == 0:
            return addr.left.id, ast.Constant(r.value // es)
    return None


def _call_may_allocate(
    call: ast.Call,
    allocating_funcs: set[str],
    known_funcs: set[str],
    ftab_may_allocate: bool = True,
    indirect_fn_vars: dict[str, set[str]] | None = None,
) -> bool:
    fn = call.func
    if isinstance(fn, ast.Name):
        if fn.id in PURE_BUILTINS:
            return False
        if fn.id in known_funcs:
            return fn.id in allocating_funcs
        if indirect_fn_vars and fn.id in indirect_fn_vars:
            return any(t in allocating_funcs for t in indirect_fn_vars[fn.id])
        return True
    if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "_rt":
        return fn.attr not in PURE_RT_METHODS
    if (
        isinstance(fn, ast.Subscript)
        and isinstance(fn.value, ast.Name)
        and fn.value.id == "_FTAB"
    ):
        return ftab_may_allocate
    return True


def _node_may_allocate(
    node: ast.AST,
    allocating_funcs: set[str],
    known_funcs: set[str],
    ftab_may_allocate: bool = True,
    indirect_fn_vars: dict[str, set[str]] | None = None,
) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and _call_may_allocate(n, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars):
            return True
    return False


def compute_allocating_funcs(tree: ast.Module) -> tuple[set[str], set[str], dict[str, set[str]], bool]:
    """Return (allocating_funcs, known_funcs, fn_written_globals, ftab_may_allocate)."""
    funcs: dict[str, ast.FunctionDef] = {
        s.name: s for s in tree.body if isinstance(s, ast.FunctionDef)
    }
    known = set(funcs.keys())
    allocating: set[str] = set()
    callees: dict[str, set[str]] = {k: set() for k in funcs}
    written_globals: dict[str, set[str]] = {k: set() for k in funcs}

    registered_fns: set[str] = set()
    ftab_has_unknown = False
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "_rt"
            and n.func.attr == "reg_fn"
            and n.args
        ):
            arg = n.args[0]
            if isinstance(arg, ast.Name) and arg.id in known:
                registered_fns.add(arg.id)
            else:
                ftab_has_unknown = True

    for fname, fn in funcs.items():
        declared_g: set[str] = set()
        for s in fn.body:
            if isinstance(s, ast.Global):
                declared_g.update(s.names)
        for n in ast.walk(fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id in declared_g:
                written_globals[fname].add(n.id)
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name):
                    if f.id in known:
                        callees[fname].add(f.id)
                    elif f.id not in PURE_BUILTINS:
                        allocating.add(fname)
                elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "_rt":
                    if f.attr not in PURE_RT_METHODS:
                        allocating.add(fname)
                elif isinstance(f, ast.Subscript) and isinstance(f.value, ast.Name) and f.value.id == "_FTAB":
                    if ftab_has_unknown:
                        allocating.add(fname)
                    else:
                        callees[fname].update(registered_fns)
                else:
                    allocating.add(fname)

    # Transitive closure for both allocating_funcs and written_globals
    changed = True
    while changed:
        changed = False
        for fname in funcs:
            if fname not in allocating:
                if any(c in allocating for c in callees[fname]):
                    allocating.add(fname)
                    changed = True
            for c in callees[fname]:
                diff = written_globals[c] - written_globals[fname]
                if diff:
                    written_globals[fname].update(diff)
                    changed = True

    fn_list_tables: dict[str, set[str]] = {}
    for s in tree.body:
        if (
            isinstance(s, ast.Assign)
            and len(s.targets) == 1
            and isinstance(s.targets[0], ast.Name)
            and isinstance(s.value, ast.List)
            and s.value.elts
            and all(isinstance(e, ast.Name) and e.id in known for e in s.value.elts)
        ):
            fn_list_tables[s.targets[0].id] = {e.id for e in s.value.elts if isinstance(e, ast.Name)}

    ftab_may_alloc = ftab_has_unknown or any(f in allocating for f in registered_fns)
    ftab_written: set[str] | None = None
    if not ftab_has_unknown:
        ftab_written = set()
        for f in registered_fns:
            ftab_written.update(written_globals.get(f, ()))
    return allocating, known, written_globals, ftab_may_alloc, ftab_written, fn_list_tables


def _modified_vars_in_node(
    node: ast.AST,
    fn_written_globals: dict[str, set[str]],
    known_funcs: set[str],
    ftab_written_globals: set[str] | None = None,
    indirect_fn_vars: dict[str, set[str]] | None = None,
) -> set[str]:
    mods: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            mods.add(n.id)
        elif isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name) and n.func.id in known_funcs:
                mods.update(fn_written_globals[n.func.id])
            elif isinstance(n.func, ast.Name) and indirect_fn_vars and n.func.id in indirect_fn_vars:
                for t in indirect_fn_vars[n.func.id]:
                    mods.update(fn_written_globals.get(t, ()))
            elif (
                isinstance(n.func, ast.Subscript)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "_FTAB"
                and ftab_written_globals is not None
            ):
                mods.update(ftab_written_globals)
            elif not (isinstance(n.func, ast.Name) and n.func.id in PURE_BUILTINS) and not (
                isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "_rt" and n.func.attr in PURE_RT_METHODS
            ):
                # Indirect or unknown call could mutate any global
                mods.add("*")
    return mods


def _make_index(base_var: str, idx: ast.expr) -> ast.expr:
    if isinstance(idx, ast.Constant) and idx.value == 0:
        return ast.Name(id=base_var, ctx=ast.Load())
    return ast.BinOp(left=ast.Name(id=base_var, ctx=ast.Load()), op=ast.Add(), right=idx)


def _make_reload_stmt(vvar: str, vreg: str, base_name: str, sz: int) -> ast.Assign:
    if sz == 1:
        sub_idx: ast.expr = ast.Constant(0)
    else:
        sub_idx = ast.BinOp(left=ast.Name(id=base_name, ctx=ast.Load()), op=ast.BitAnd(), right=ast.Constant(sz - 1))
    return ast.Assign(
        targets=[ast.Name(id=vvar, ctx=ast.Store())],
        value=ast.Subscript(value=ast.Name(id=vreg, ctx=ast.Load()), slice=sub_idx, ctx=ast.Load()),
    )


def hoist_views_in_func(
    fn: ast.FunctionDef,
    allocating_funcs: set[str],
    known_funcs: set[str],
    fn_written_globals: dict[str, set[str]],
    mod_globals: set[str],
    ftab_may_allocate: bool = True,
    ftab_written_globals: set[str] | None = None,
    fn_list_tables: dict[str, set[str]] | None = None,
) -> tuple[int, int]:
    """Hoist loop-invariant typed HEAP views in fn. Returns (hoisted_views, reloads_inserted)."""
    vid = [0]
    total_hoisted = [0]
    total_reloads = [0]

    # Collect local variables only assigned None or fn_list_tables[tab][idx]
    indirect_fn_vars: dict[str, set[str]] = {}
    if fn_list_tables:
        var_targets: dict[str, set[str]] = {}
        var_bad: set[str] = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                nm = n.targets[0].id
                if isinstance(n.value, ast.Constant) and n.value.value is None:
                    continue
                if (
                    isinstance(n.value, ast.Subscript)
                    and isinstance(n.value.value, ast.Name)
                    and n.value.value.id in fn_list_tables
                ):
                    var_targets.setdefault(nm, set()).update(fn_list_tables[n.value.value.id])
                    continue
                var_bad.add(nm)
        for nm, tgts in var_targets.items():
            if nm not in var_bad:
                indirect_fn_vars[nm] = tgts

    def process_loop(loop: ast.For | ast.While) -> list[ast.stmt]:
        # First recurse into nested loops inside body/orelse?
        # Better: hoist at outermost loop where base is invariant!
        mods = _modified_vars_in_node(loop, fn_written_globals, known_funcs, ftab_written_globals, indirect_fn_vars)
        unknown_global_mod = "*" in mods

        def is_invariant(base_name: str) -> bool:
            if base_name in mods:
                return False
            if unknown_global_mod and base_name in mod_globals:
                return False
            return True

        # Find all typed accesses inside loop body
        # Map (base_name, vreg, sz, sh) -> local view var name
        needed_views: dict[tuple[str, str, int, int], str] = {}
        # Map (base_name, sh) -> local shifted base var name (only when sz > 1)
        needed_bases: dict[tuple[str, int], str] = {}

        def scan_expr_for_views(node: ast.AST) -> None:
            for n in ast.walk(node):
                if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Name) and n.value.func.id in READ_VIEWS
                    and len(n.value.args) == 2 and isinstance(n.value.args[0], ast.Name) and n.value.args[0].id == "_H"
                    and isinstance(n.slice, ast.Constant) and n.slice.value == 0):
                    vreg, sz, sh = READ_VIEWS[n.value.func.id]
                    sp = _split_scaled(n.value.args[1], sz)
                    if sp is not None and is_invariant(sp[0]):
                        key = (sp[0], vreg, sz, sh)
                        if key not in needed_views:
                            vid[0] += 1
                            needed_views[key] = f"_vh{vid[0]}"
                        if sz > 1 and (sp[0], sh) not in needed_bases:
                            vid[0] += 1
                            needed_bases[(sp[0], sh)] = f"_vb{vid[0]}"
                elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                      and n.func.id in WRITE_VIEWS and len(n.args) == 3
                      and isinstance(n.args[0], ast.Name) and n.args[0].id == "_H"):
                    vreg, sz, sh, _ = WRITE_VIEWS[n.func.id]
                    sp = _split_scaled(n.args[1], sz)
                    if sp is not None and is_invariant(sp[0]):
                        key = (sp[0], vreg, sz, sh)
                        if key not in needed_views:
                            vid[0] += 1
                            needed_views[key] = f"_vh{vid[0]}"
                        if sz > 1 and (sp[0], sh) not in needed_bases:
                            vid[0] += 1
                            needed_bases[(sp[0], sh)] = f"_vb{vid[0]}"

        # Scan only non-allocating statements (if a single statement both allocates and accesses,
        # keep that single access on struct for safety, while still reloading after it)
        def scan_stmts(stmts: list[ast.stmt]) -> None:
            for st in stmts:
                if isinstance(st, (ast.If, ast.While, ast.For)):
                    if isinstance(st, (ast.If, ast.While)):
                        if not _node_may_allocate(st.test, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars):
                            scan_expr_for_views(st.test)
                    elif isinstance(st, ast.For):
                        if not _node_may_allocate(st.iter, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars):
                            scan_expr_for_views(st.iter)
                    scan_stmts(st.body)
                    scan_stmts(st.orelse)
                else:
                    if not _node_may_allocate(st, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars):
                        scan_expr_for_views(st)

        if isinstance(loop, ast.While) and not _node_may_allocate(loop.test, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars):
            scan_expr_for_views(loop.test)
        scan_stmts(loop.body)

        if not needed_views:
            # Recurse into child statements to hoist inner loops where more vars may be invariant
            loop.body = process_block(loop.body)
            loop.orelse = process_block(loop.orelse)
            return [loop]

        # Build preamble statements
        preamble: list[ast.stmt] = []
        for (bname, sh), bvar in needed_bases.items():
            preamble.append(ast.Assign(
                targets=[ast.Name(id=bvar, ctx=ast.Store())],
                value=ast.BinOp(left=ast.Name(id=bname, ctx=ast.Load()), op=ast.RShift(), right=ast.Constant(sh)),
            ))
        for (bname, vreg, sz, sh), vvar in needed_views.items():
            preamble.append(_make_reload_stmt(vvar, vreg, bname, sz))
            total_hoisted[0] += 1

        def make_all_reloads() -> list[ast.stmt]:
            total_reloads[0] += len(needed_views)
            return [_make_reload_stmt(vvar, vreg, bname, sz) for (bname, vreg, sz, _), vvar in needed_views.items()]

        unsigned_view_masks: dict[str, int] = {}
        _uvm = {"_VB": 0xFF, "_VH": 0xFFFF, "_VI": 0xFFFFFFFF, "_VQ": 0xFFFFFFFFFFFFFFFF}
        for (_, vreg, _, _), vvar in needed_views.items():
            if vreg in _uvm:
                unsigned_view_masks[vvar] = _uvm[vreg]

        def _needs_mask(val_expr: ast.expr, mask: int) -> bool:
            if isinstance(val_expr, ast.Constant) and isinstance(val_expr.value, int):
                return not (0 <= val_expr.value <= mask)
            if isinstance(val_expr, ast.BinOp) and isinstance(val_expr.op, ast.BitAnd):
                for side in (val_expr.left, val_expr.right):
                    if isinstance(side, ast.Constant) and isinstance(side.value, int) and 0 <= side.value <= mask:
                        return False
            if isinstance(val_expr, ast.Subscript) and isinstance(val_expr.value, ast.Name):
                vm = unsigned_view_masks.get(val_expr.value.id)
                if vm is not None and vm <= mask:
                    return False
            return True

        class ViewRewriter(ast.NodeTransformer):
            def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
                self.generic_visit(node)
                if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                    and node.value.func.id in READ_VIEWS
                    and len(node.value.args) == 2
                    and isinstance(node.value.args[0], ast.Name) and node.value.args[0].id == "_H"
                    and isinstance(node.slice, ast.Constant) and node.slice.value == 0):
                    vreg, sz, sh = READ_VIEWS[node.value.func.id]
                    sp = _split_scaled(node.value.args[1], sz)
                    if sp is not None:
                        key = (sp[0], vreg, sz, sh)
                        if key in needed_views:
                            vvar = needed_views[key]
                            bvar = sp[0] if sz == 1 else needed_bases[(sp[0], sh)]
                            return ast.Subscript(
                                value=ast.Name(id=vvar, ctx=ast.Load()),
                                slice=_make_index(bvar, sp[1]),
                                ctx=ast.Load(),
                            )
                return node

            def visit_Expr(self, node: ast.Expr) -> ast.AST:
                self.generic_visit(node)
                if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                    and node.value.func.id in WRITE_VIEWS and len(node.value.args) == 3
                    and isinstance(node.value.args[0], ast.Name) and node.value.args[0].id == "_H"):
                    vreg, sz, sh, mask = WRITE_VIEWS[node.value.func.id]
                    sp = _split_scaled(node.value.args[1], sz)
                    if sp is not None:
                        key = (sp[0], vreg, sz, sh)
                        if key in needed_views:
                            vvar = needed_views[key]
                            bvar = sp[0] if sz == 1 else needed_bases[(sp[0], sh)]
                            val_expr = node.value.args[2]
                            if mask is not None and _needs_mask(val_expr, mask):
                                val_expr = ast.BinOp(left=val_expr, op=ast.BitAnd(), right=ast.Constant(mask))
                            return ast.Assign(
                                targets=[ast.Subscript(
                                    value=ast.Name(id=vvar, ctx=ast.Store()),
                                    slice=_make_index(bvar, sp[1]),
                                    ctx=ast.Store(),
                                )],
                                value=val_expr,
                            )
                return node

        rw = ViewRewriter()

        def rewrite_and_reload(stmts: list[ast.stmt]) -> list[ast.stmt]:
            out: list[ast.stmt] = []
            for st in stmts:
                if isinstance(st, ast.If):
                    test_alloc = _node_may_allocate(st.test, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars)
                    if not test_alloc:
                        st.test = rw.visit(st.test)
                    st.body = rewrite_and_reload(st.body)
                    st.orelse = rewrite_and_reload(st.orelse)
                    if test_alloc:
                        st.body = make_all_reloads() + st.body
                        st.orelse = make_all_reloads() + st.orelse
                    out.append(st)
                elif isinstance(st, ast.While):
                    test_alloc = _node_may_allocate(st.test, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars)
                    if not test_alloc:
                        st.test = rw.visit(st.test)
                    st.body = rewrite_and_reload(st.body)
                    st.orelse = rewrite_and_reload(st.orelse)
                    if test_alloc:
                        st.body = make_all_reloads() + st.body
                    out.append(st)
                    if test_alloc:
                        out.extend(make_all_reloads())
                elif isinstance(st, ast.For):
                    iter_alloc = _node_may_allocate(st.iter, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars)
                    if not iter_alloc:
                        st.iter = rw.visit(st.iter)
                    st.body = rewrite_and_reload(st.body)
                    st.orelse = rewrite_and_reload(st.orelse)
                    out.append(st)
                    if iter_alloc:
                        out.extend(make_all_reloads())
                else:
                    st_alloc = _node_may_allocate(st, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars)
                    if not st_alloc:
                        st = rw.visit(st)
                    out.append(st)
                    if st_alloc:
                        out.extend(make_all_reloads())
            return out

        loop_test_alloc = isinstance(loop, ast.While) and _node_may_allocate(loop.test, allocating_funcs, known_funcs, ftab_may_allocate, indirect_fn_vars)
        if isinstance(loop, ast.While) and not loop_test_alloc:
            loop.test = rw.visit(loop.test)
        loop.body = rewrite_and_reload(loop.body)
        if loop_test_alloc:
            loop.body = make_all_reloads() + loop.body

        # Now also hoist inner loops for any remaining non-hoisted inner-loop-invariant pointers
        loop.body = process_block(loop.body)
        loop.orelse = process_block(loop.orelse)

        return preamble + [loop]

    def process_block(stmts: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for st in stmts:
            if isinstance(st, (ast.For, ast.While)):
                out.extend(process_loop(st))
            else:
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, list):
                        setattr(st, attr, process_block(sub))
                out.append(st)
        return out

    fn.body = process_block(fn.body)
    return total_hoisted[0], total_reloads[0]


def optimize_file(in_py: str, out_py: str, quiet: bool = False) -> dict[str, int]:
    with open(in_py) as f:
        src = f.read()
    if sys.byteorder != "little":
        with open(out_py, "w") as f:
            f.write(src)
        return {"hoisted": 0, "reloads": 0}

    tree = ast.parse(src)
    # Only optimize --no-asan flat-ABI files (which bind _H via _rt.struct_ops())
    struct_ops_idx = -1
    for idx, s in enumerate(tree.body):
        if isinstance(s, ast.Assign) and isinstance(s.value, ast.Call):
            fn = s.value.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "_rt" and fn.attr == "struct_ops":
                struct_ops_idx = idx
                break
    if struct_ops_idx < 0:
        with open(out_py, "w") as f:
            f.write(src)
        return {"hoisted": 0, "reloads": 0}

    mod_globals: set[str] = set()
    for s in tree.body:
        if isinstance(s, ast.Assign):
            for t in s.targets:
                if isinstance(t, ast.Name):
                    mod_globals.add(t.id)
                elif isinstance(t, ast.Tuple):
                    for e in t.elts:
                        if isinstance(e, ast.Name):
                            mod_globals.add(e.id)

    allocating, known, written_globals, ftab_may_alloc, ftab_written, fn_list_tables = compute_allocating_funcs(tree)
    total_hoisted = 0
    total_reloads = 0
    for s in tree.body:
        if isinstance(s, ast.FunctionDef):
            h, r = hoist_views_in_func(
                s, allocating, known, written_globals, mod_globals,
                ftab_may_allocate=ftab_may_alloc,
                ftab_written_globals=ftab_written,
                fn_list_tables=fn_list_tables,
            )
            total_hoisted += h
            total_reloads += r

    if total_hoisted > 0:
        bind_stmt = ast.parse("_Vb, _VB, _Vh, _VH, _Vi, _VI, _Vq, _VQ, _Vf, _Vd = _rt.view_ops()\n").body[0]
        tree.body.insert(struct_ops_idx + 1, bind_stmt)

    ast.fix_missing_locations(tree)
    with open(out_py, "w") as f:
        f.write(ast.unparse(tree))
    if not quiet:
        print(f"opt_views: hoisted={total_hoisted} views, reloads={total_reloads}")
    return {"hoisted": total_hoisted, "reloads": total_reloads}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.stderr.write("usage: opt_views.py <input_noasan.py> <output_views.py>\n")
        sys.exit(2)
    optimize_file(sys.argv[1], sys.argv[2])

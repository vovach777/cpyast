#!/usr/bin/env python3
"""Post-processor optimization pass for cpyast `--no-asan` (`any-cpython-any-f64`).

What it does
------------
1. Aggressive inlining (`inline_pass`):
   - Inlines internal, non-recursive, single-exit functions that are not `main`
     and not address-taken via `_rt.reg_fn`.
   - Single-caller functions up to 300 statements are inlined unconditionally.
   - Multi-caller pointer-using functions are inlined up to 60 statements (or up
     to 120 statements when called at most 4 times).
   - Prunes dead inlined function definitions (zero remaining references and not
     address-taken) so unused parameter signatures do not block global promotion.
2. Whole-module static `list` promotion (`promote_lists_module`):
   - Analyzes all `_rt.malloc`, `_rt.arr`, and `_rt.slot` allocations across both
     local variables and module-level globals (including copy chains such as
     pointer swaps or `g_buf = local_buf`).
   - Promotes a connected component to native Python `list` (`[0] * n` / `[0.0] * n`)
     iff EVERY access is a homogeneous typed `_u*`/`_p*` load/store with matching
     element stride, null check (`not p`, `if p:`, `p == 0`, `p != 0`), or
     `_rt.free(p)`, with zero escapes, zero casts, and static size <= `MAX_LIST_ELEMS`
     (262144 elements, ~9 MiB max per list).
   - Makes zero alignment assumptions and emits zero `deopt` paths; any buffer
     that fails static verification stays in flat `HEAP` untouched.

Limitations
-----------
- Intended ONLY for `--no-asan` output (flat `HEAP` with `_u*`/`_p*` helpers).
- Does not inline functions with early `return` statements or recursion.
- Dynamic `malloc(n * sizeof(T))` sizes are checked for exact element-size
  divisibility statically; runtime `n <= MAX_LIST_ELEMS` guarding for arbitrary
  untrusted inputs is deferred to full compiler integration.
- Byte-oriented (`char*` / `uint8_t*`) buffers and `memcpy`/`memset` targets
  remain in flat `HEAP`.

How to run
----------
    python3 opt_list.py <input_noasan.py> <output_opt.py>
"""
from __future__ import annotations
import ast
import copy
import sys

MAX_LIST_ELEMS = 262144  # ~9 MiB max per promoted Python list

FMT_BY_U = {
    "_ui": ("i", 4, 0), "_uI": ("I", 4, 0),
    "_uf": ("f", 4, 0.0), "_uF": ("d", 8, 0.0),
    "_uq": ("q", 8, 0), "_uQ": ("Q", 8, 0),
}
FMT_BY_P = {
    "_pi": ("i", 4, 0), "_pI": ("I", 4, 0),
    "_pf": ("f", 4, 0.0), "_pF": ("d", 8, 0.0),
    "_pq": ("q", 8, 0), "_pQ": ("Q", 8, 0),
}


def _count_stmts(stmts: list[ast.stmt]) -> int:
    n = 0
    for s in stmts:
        n += 1
        for attr in ("body", "orelse", "finalbody"):
            sub = getattr(s, attr, None)
            if isinstance(sub, list):
                n += _count_stmts(sub)
    return n


def _has_early_return(stmts: list[ast.stmt]) -> bool:
    """True if any Return appears anywhere except as the very last top-level stmt."""
    for idx, s in enumerate(stmts):
        if isinstance(s, ast.Return):
            if idx != len(stmts) - 1:
                return True
        else:
            for node in ast.walk(s):
                if isinstance(node, ast.Return):
                    return True
    return False


def _uses_or_returns_ptr(fn: ast.FunctionDef) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and (n.func.id in FMT_BY_U or n.func.id in FMT_BY_P):
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("malloc", "calloc", "free", "arr", "slot"):
            return True
    return False


def _rename_locals(fn: ast.FunctionDef, prefix: str, globals_set: set[str]) -> tuple[list[str], list[ast.stmt]]:
    """Return (renamed_param_names, cloned_body) with all local vars renamed."""
    body = copy.deepcopy(fn.body)
    declared_globals: set[str] = set()
    cleaned_body: list[ast.stmt] = []
    for s in body:
        if isinstance(s, ast.Global):
            declared_globals.update(s.names)
        else:
            cleaned_body.append(s)
    params = [a.arg for a in fn.args.args]
    locals_set = set(params)
    for s in cleaned_body:
        for n in ast.walk(s):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id not in declared_globals and n.id not in globals_set:
                locals_set.add(n.id)

    class Renamer(ast.NodeTransformer):
        def visit_Name(self, n: ast.Name) -> ast.AST:
            if n.id in locals_set:
                return ast.Name(id=f"{prefix}{n.id}", ctx=n.ctx)
            return n

    ren = Renamer()
    new_body = [ren.visit(s) for s in cleaned_body]
    return [f"{prefix}{p}" for p in params], new_body


def inline_pass(tree: ast.Module) -> tuple[ast.Module, list[str]]:
    funcs: dict[str, ast.FunctionDef] = {
        s.name: s for s in tree.body if isinstance(s, ast.FunctionDef)
    }
    mod_globals: set[str] = set(funcs.keys())
    ftab_taken: set[str] = set()
    for s in tree.body:
        if isinstance(s, ast.Assign):
            for t in s.targets:
                if isinstance(t, ast.Name):
                    mod_globals.add(t.id)
                elif isinstance(t, ast.Tuple):
                    for e in t.elts:
                        if isinstance(e, ast.Name):
                            mod_globals.add(e.id)
        for n in ast.walk(s):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "reg_fn":
                if n.args and isinstance(n.args[0], ast.Name):
                    ftab_taken.add(n.args[0].id)

    callees: dict[str, set[str]] = {k: set() for k in funcs}
    call_cnt: dict[str, int] = {k: 0 for k in funcs}
    for fname, fn in funcs.items():
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs:
                callees[fname].add(n.func.id)
                call_cnt[n.func.id] += 1

    recursive: set[str] = set()
    for fname in funcs:
        seen = set()
        stack = list(callees[fname])
        while stack:
            cur = stack.pop()
            if cur == fname:
                recursive.add(fname)
                break
            if cur not in seen:
                seen.add(cur)
                stack.extend(callees.get(cur, ()))

    inlineable: set[str] = set()
    for fname, fn in funcs.items():
        if fname in ("f_main", "main") or fname in recursive or fname in ftab_taken:
            continue
        if _has_early_return(fn.body):
            continue
        sz = _count_stmts(fn.body)
        if call_cnt[fname] == 1 and sz <= 300:
            inlineable.add(fname)
        elif _uses_or_returns_ptr(fn) and (sz <= 60 or (sz <= 120 and call_cnt[fname] <= 4)):
            inlineable.add(fname)

    fn_globals: dict[str, set[str]] = {}
    for fname, fn in funcs.items():
        gs: set[str] = set()
        for s in fn.body:
            if isinstance(s, ast.Global):
                gs.update(s.names)
        fn_globals[fname] = gs

    il_id = [0]
    inlined_names: list[str] = []

    def expand_stmts(stmts: list[ast.stmt], caller_globals: set[str]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for s in stmts:
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name) and s.value.func.id in inlineable:
                cname = s.value.func.id
                callee = funcs[cname]
                il_id[0] += 1
                pnames, cbody = _rename_locals(callee, f"_il{il_id[0]}_", mod_globals)
                caller_globals.update(fn_globals[cname])
                for pn, arg in zip(pnames, s.value.args):
                    out.append(ast.Assign(targets=[ast.Name(id=pn, ctx=ast.Store())], value=arg))
                if cbody and isinstance(cbody[-1], ast.Return):
                    ret = cbody.pop()
                    if ret.value is not None:
                        cbody.append(ast.Expr(value=ret.value))
                out.extend(expand_stmts(cbody, caller_globals))
                inlined_names.append(cname)
                continue
            if (isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)
                and isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Name) and s.value.func.id in inlineable):
                cname = s.value.func.id
                callee = funcs[cname]
                il_id[0] += 1
                pnames, cbody = _rename_locals(callee, f"_il{il_id[0]}_", mod_globals)
                caller_globals.update(fn_globals[cname])
                for pn, arg in zip(pnames, s.value.args):
                    out.append(ast.Assign(targets=[ast.Name(id=pn, ctx=ast.Store())], value=arg))
                if cbody and isinstance(cbody[-1], ast.Return):
                    ret = cbody.pop()
                    ret_val = ret.value if ret.value is not None else ast.Constant(0)
                    cbody.append(ast.Assign(targets=[s.targets[0]], value=ret_val))
                else:
                    cbody.append(ast.Assign(targets=[s.targets[0]], value=ast.Constant(0)))
                out.extend(expand_stmts(cbody, caller_globals))
                inlined_names.append(cname)
                continue
            for attr in ("body", "orelse", "finalbody"):
                sub = getattr(s, attr, None)
                if isinstance(sub, list):
                    setattr(s, attr, expand_stmts(sub, caller_globals))
            out.append(s)
        return out

    for _ in range(4):
        before = len(inlined_names)
        for fname, fn in funcs.items():
            cg = set(fn_globals[fname])
            fn.body = expand_stmts(fn.body, cg)
            added = cg - fn_globals[fname]
            if added:
                fn.body.insert(0, ast.Global(names=sorted(added)))
                fn_globals[fname] = cg
        if len(inlined_names) == before:
            break

    # Prune dead inlined functions (not address-taken and zero remaining references)
    inlined_set = set(inlined_names)
    live_refs: set[str] = set()
    for s in tree.body:
        if isinstance(s, ast.FunctionDef) and s.name in inlined_set and s.name not in ftab_taken:
            continue
        for n in ast.walk(s):
            if isinstance(n, ast.Name) and n.id in inlined_set:
                live_refs.add(n.id)
    tree.body = [
        s for s in tree.body
        if not (isinstance(s, ast.FunctionDef) and s.name in inlined_set and s.name not in ftab_taken and s.name not in live_refs)
    ]

    return tree, sorted(inlined_set)


def _match_alloc(val: ast.expr) -> tuple[str, ast.expr, int] | None:
    if not (isinstance(val, ast.Call) and isinstance(val.func, ast.Attribute)
            and isinstance(val.func.value, ast.Name) and val.func.value.id == "_rt"):
        return None
    attr = val.func.attr
    sz_map = {"i": 4, "I": 4, "f": 4, "d": 8, "q": 8, "Q": 8}
    if attr == "malloc" and len(val.args) >= 1:
        return ("malloc", val.args[0], 0)
    if attr == "arr" and len(val.args) == 2 and isinstance(val.args[1], ast.Constant):
        fmt = val.args[1].value
        if fmt in sz_map:
            return ("arr", val.args[0], sz_map[fmt])
    if attr == "slot" and len(val.args) >= 1 and isinstance(val.args[0], ast.Constant):
        fmt = val.args[0].value
        if fmt in sz_map:
            v = val.args[1] if len(val.args) > 1 else ast.Constant(0)
            return ("slot", v, sz_map[fmt])
    return None


def _split_scaled(addr: ast.expr, es: int) -> tuple[str, ast.expr] | None:
    if isinstance(addr, ast.Name):
        return addr.id, ast.Constant(0)
    if isinstance(addr, ast.BinOp) and isinstance(addr.op, ast.Add) and isinstance(addr.left, ast.Name):
        r = addr.right
        if isinstance(r, ast.BinOp) and isinstance(r.op, ast.Mult):
            if isinstance(r.right, ast.Constant) and r.right.value == es:
                return addr.left.id, r.left
            if isinstance(r.left, ast.Constant) and r.left.value == es:
                return addr.left.id, r.right
        if isinstance(r, ast.Constant) and isinstance(r.value, int) and r.value % es == 0:
            return addr.left.id, ast.Constant(r.value // es)
    return None


def _div_bytes(nbytes: ast.expr, es: int) -> ast.expr | None:
    if isinstance(nbytes, ast.Constant) and isinstance(nbytes.value, int) and nbytes.value % es == 0:
        return ast.Constant(nbytes.value // es)
    if isinstance(nbytes, ast.BinOp) and isinstance(nbytes.op, ast.Mult):
        if isinstance(nbytes.right, ast.Constant) and nbytes.right.value == es:
            return nbytes.left
        if isinstance(nbytes.left, ast.Constant) and nbytes.left.value == es:
            return nbytes.right
    return None


def promote_lists_module(tree: ast.Module) -> tuple[int, list[str]]:
    """Whole-module homogeneous non-escaping list promotion for both locals and globals."""
    funcs: dict[str, ast.FunctionDef] = {
        s.name: s for s in tree.body if isinstance(s, ast.FunctionDef)
    }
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

    fn_declared_globals: dict[str, set[str]] = {}
    for fname, fn in funcs.items():
        gs = set()
        for s in fn.body:
            if isinstance(s, ast.Global):
                gs.update(s.names)
        fn_declared_globals[fname] = gs

    def key_of(scope: str, name: str) -> tuple[str, str]:
        if scope == "G":
            return ("G", name)
        if name in fn_declared_globals[scope] or name in mod_globals:
            return ("G", name)
        return (scope, name)

    allocs: dict[tuple[str, str], list[tuple[str, ast.expr, int]]] = {}
    assign_copies: list[tuple[tuple[str, str], tuple[str, str]]] = []

    def scan_allocs(scope: str, nodes: list[ast.stmt]) -> None:
        for st in nodes:
            for n in ast.walk(st):
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    dk = key_of(scope, n.targets[0].id)
                    m = _match_alloc(n.value)
                    if m is not None:
                        allocs.setdefault(dk, []).append(m)
                    elif isinstance(n.value, ast.Name):
                        sk = key_of(scope, n.value.id)
                        assign_copies.append((dk, sk))

    top_non_fn = [s for s in tree.body if not isinstance(s, ast.FunctionDef)]
    scan_allocs("G", top_non_fn)
    for fname, fn in funcs.items():
        scan_allocs(fname, fn.body)

    if not allocs:
        return 0, []

    cands: set[tuple[str, str]] = set(allocs.keys())
    changed = True
    while changed:
        changed = False
        for dk, sk in assign_copies:
            if sk in cands and dk not in cands:
                cands.add(dk); changed = True
            elif dk in cands and sk not in cands:
                cands.add(sk); changed = True

    cand_fmt: dict[tuple[str, str], set[tuple[str, int, object]]] = {c: set() for c in cands}
    disqualified: set[tuple[str, str]] = set()

    for fname, fn in funcs.items():
        for a in fn.args.args:
            k = (fname, a.arg)
            if k in cands:
                disqualified.add(k)

    def inspect_scope(scope: str, nodes: list[ast.stmt]) -> None:
        parent: dict[int, ast.AST] = {}
        for st in nodes:
            for p in ast.walk(st):
                for ch in ast.iter_child_nodes(p):
                    parent[id(ch)] = p

        for st in nodes:
            for n in ast.walk(st):
                if not isinstance(n, ast.Name):
                    continue
                k = key_of(scope, n.id)
                if k not in cands:
                    continue
                p = parent.get(id(n))
                if isinstance(n.ctx, ast.Store):
                    if isinstance(p, ast.Assign) and len(p.targets) == 1:
                        rhs = p.value
                        if _match_alloc(rhs) is not None:
                            continue
                        if isinstance(rhs, ast.Constant) and rhs.value == 0:
                            continue
                        if isinstance(rhs, ast.Name) and key_of(scope, rhs.id) in cands:
                            continue
                    disqualified.add(k)
                    continue

                if (isinstance(p, ast.Assign) and p.value is n and len(p.targets) == 1
                    and isinstance(p.targets[0], ast.Name) and key_of(scope, p.targets[0].id) in cands):
                    continue
                if isinstance(p, ast.Call) and isinstance(p.func, ast.Attribute) and p.func.attr == "free" and p.args and p.args[0] is n:
                    continue
                if isinstance(p, ast.UnaryOp) and isinstance(p.op, ast.Not):
                    continue
                if isinstance(p, ast.If) and p.test is n:
                    continue
                if isinstance(p, ast.Compare) and len(p.ops) == 1 and isinstance(p.ops[0], (ast.Eq, ast.NotEq)):
                    other = p.comparators[0] if p.left is n else p.left
                    if isinstance(other, ast.Constant) and other.value == 0:
                        continue

                call_node = None
                addr_node = None
                if isinstance(p, ast.BinOp) and isinstance(p.op, ast.Add) and p.left is n:
                    gp = parent.get(id(p))
                    if isinstance(gp, ast.Call):
                        call_node = gp
                        addr_node = p
                elif isinstance(p, ast.Call):
                    call_node = p
                    addr_node = n

                if call_node is not None and isinstance(call_node.func, ast.Name):
                    fid = call_node.func.id
                    if fid in FMT_BY_U and len(call_node.args) == 2 and call_node.args[1] is addr_node:
                        ggp = parent.get(id(call_node))
                        if isinstance(ggp, ast.Subscript) and isinstance(ggp.slice, ast.Constant) and ggp.slice.value == 0:
                            fmt, es, zero = FMT_BY_U[fid]
                            if _split_scaled(addr_node, es) is not None:
                                cand_fmt[k].add((fmt, es, zero))
                                continue
                    if fid in FMT_BY_P and len(call_node.args) == 3 and call_node.args[1] is addr_node:
                        fmt, es, zero = FMT_BY_P[fid]
                        if _split_scaled(addr_node, es) is not None:
                            cand_fmt[k].add((fmt, es, zero))
                            continue

                disqualified.add(k)

    inspect_scope("G", top_non_fn)
    for fname, fn in funcs.items():
        inspect_scope(fname, fn.body)

    changed = True
    while changed:
        changed = False
        for dk, sk in assign_copies:
            if dk in cands and sk in cands:
                if dk in disqualified and sk not in disqualified:
                    disqualified.add(sk); changed = True
                elif sk in disqualified and dk not in disqualified:
                    disqualified.add(dk); changed = True
                u = cand_fmt[dk] | cand_fmt[sk]
                if u != cand_fmt[dk] or u != cand_fmt[sk]:
                    cand_fmt[dk] = set(u)
                    cand_fmt[sk] = set(u)
                    changed = True

    promoted: dict[tuple[str, str], tuple[str, int, object]] = {}
    for k in cands:
        if k in disqualified or len(cand_fmt[k]) != 1:
            continue
        fmt, es, zero = next(iter(cand_fmt[k]))
        ok = True
        for kind, arg, es_h in allocs.get(k, ()):
            if kind == "malloc":
                cnt = _div_bytes(arg, es)
                if cnt is None:
                    ok = False
                elif isinstance(cnt, ast.Constant) and isinstance(cnt.value, int) and cnt.value > MAX_LIST_ELEMS:
                    ok = False
            elif kind == "arr":
                if es_h != es:
                    ok = False
                elif isinstance(arg, ast.Constant) and isinstance(arg.value, int) and arg.value > MAX_LIST_ELEMS:
                    ok = False
            elif kind == "slot":
                if es_h != es:
                    ok = False
        if ok:
            promoted[k] = (fmt, es, zero)

    changed = True
    while changed:
        changed = False
        for dk, sk in assign_copies:
            if (dk in promoted) != (sk in promoted):
                if dk in promoted:
                    del promoted[dk]; changed = True
                if sk in promoted:
                    del promoted[sk]; changed = True

    if not promoted:
        return 0, []

    def rewrite_scope(scope: str, nodes: list[ast.stmt]) -> list[ast.stmt]:
        class Rewriter(ast.NodeTransformer):
            def visit_Assign(self, node: ast.Assign) -> ast.AST:
                self.generic_visit(node)
                if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    k = key_of(scope, node.targets[0].id)
                    if k in promoted:
                        fmt, es, zero = promoted[k]
                        if isinstance(node.value, ast.Constant) and node.value.value == 0:
                            node.value = ast.Constant(None)
                            return node
                        m = _match_alloc(node.value)
                        if m is not None:
                            kind, arg, _ = m
                            if kind == "malloc":
                                cnt = _div_bytes(arg, es)
                                assert cnt is not None
                                node.value = ast.BinOp(left=ast.List(elts=[ast.Constant(zero)], ctx=ast.Load()), op=ast.Mult(), right=cnt)
                                return node
                            if kind == "arr":
                                node.value = ast.BinOp(left=ast.List(elts=[ast.Constant(zero)], ctx=ast.Load()), op=ast.Mult(), right=arg)
                                return node
                            if kind == "slot":
                                node.value = ast.List(elts=[arg], ctx=ast.Load())
                                return node
                return node

            def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
                self.generic_visit(node)
                if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                    and node.value.func.id in FMT_BY_U
                    and isinstance(node.slice, ast.Constant) and node.slice.value == 0):
                    fmt, es, _ = FMT_BY_U[node.value.func.id]
                    sp = _split_scaled(node.value.args[1], es)
                    if sp is not None and key_of(scope, sp[0]) in promoted:
                        return ast.Subscript(value=ast.Name(id=sp[0], ctx=ast.Load()), slice=sp[1], ctx=ast.Load())
                return node

            def visit_Expr(self, node: ast.Expr) -> ast.AST:
                self.generic_visit(node)
                if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id in FMT_BY_P:
                    fmt, es, _ = FMT_BY_P[node.value.func.id]
                    sp = _split_scaled(node.value.args[1], es)
                    if sp is not None and key_of(scope, sp[0]) in promoted:
                        return ast.Assign(
                            targets=[ast.Subscript(value=ast.Name(id=sp[0], ctx=ast.Store()), slice=sp[1], ctx=ast.Store())],
                            value=node.value.args[2],
                        )
                if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "free" and node.value.args
                    and isinstance(node.value.args[0], ast.Name) and key_of(scope, node.value.args[0].id) in promoted):
                    return ast.Expr(value=ast.Constant(0))
                return node

            def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
                self.generic_visit(node)
                if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Name) and key_of(scope, node.operand.id) in promoted:
                    return ast.Compare(left=node.operand, ops=[ast.Is()], comparators=[ast.Constant(None)])
                return node

            def visit_If(self, node: ast.If) -> ast.AST:
                self.generic_visit(node)
                if isinstance(node.test, ast.Name) and key_of(scope, node.test.id) in promoted:
                    node.test = ast.Compare(left=node.test, ops=[ast.IsNot()], comparators=[ast.Constant(None)])
                return node

            def visit_Compare(self, node: ast.Compare) -> ast.AST:
                self.generic_visit(node)
                if len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
                    if isinstance(node.left, ast.Name) and key_of(scope, node.left.id) in promoted and isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value == 0:
                        op = ast.Is() if isinstance(node.ops[0], ast.Eq) else ast.IsNot()
                        return ast.Compare(left=node.left, ops=[op], comparators=[ast.Constant(None)])
                return node

        rw = Rewriter()
        return [rw.visit(s) for s in nodes]

    new_top: list[ast.stmt] = []
    for s in tree.body:
        if isinstance(s, ast.FunctionDef):
            s.body = rewrite_scope(s.name, s.body)
            new_top.append(s)
        else:
            new_top.extend(rewrite_scope("G", [s]))
    tree.body = new_top

    global_promoted = sorted(name for sc, name in promoted if sc == "G")
    return len(promoted), global_promoted


def optimize_file(in_py: str, out_py: str, quiet: bool = False) -> dict[str, object]:
    with open(in_py) as f:
        tree = ast.parse(f.read())
    tree, inlined = inline_pass(tree)
    total_promoted, global_promoted = promote_lists_module(tree)
    ast.fix_missing_locations(tree)
    with open(out_py, "w") as f:
        f.write(ast.unparse(tree))
    if not quiet:
        print(f"opt_list: inlined={inlined} ({len(inlined)} funcs), promoted={total_promoted} buffers (globals={global_promoted})")
    return {
        "inlined": inlined,
        "promoted": total_promoted,
        "global_promoted": global_promoted,
    }


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.stderr.write("usage: opt_list.py <input_noasan.py> <output_opt.py>\n")
        sys.exit(2)
    optimize_file(sys.argv[1], sys.argv[2])

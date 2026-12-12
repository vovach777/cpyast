"""AST-based code compactor for cpyast (--compact).

Performs frequency-ordered identifier minification (locals, parameters, globals,
functions, temporaries), strips docstrings/annotations/comments, and emits
1-space indented Python. Preserves externally visible symbols (entry point,
runtime string-looked-up globals such as `_LMAP`, and public runtime exports).
"""

from __future__ import annotations

import ast
import builtins
import keyword
from collections import Counter

_BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins)) | frozenset(keyword.kwlist) | frozenset(
    getattr(keyword, "softkwlist", ())
)

_FIRST_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_CONT_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _iter_idents():
    """Yield valid Python identifiers shortest-first: a..z, A..Z, aa..ZZ, a0..Z9, ..."""
    for c in _FIRST_CHARS:
        yield c
    for c1 in _FIRST_CHARS:
        for c2 in _CONT_CHARS:
            yield c1 + c2
    for c1 in _FIRST_CHARS:
        for c2 in _CONT_CHARS:
            for c3 in _CONT_CHARS:
                yield c1 + c2 + c3


def _alloc_names(
    names_by_freq: list[str],
    reserved: set[str],
) -> dict[str, str]:
    """Assign shortest available identifiers to names_by_freq (most frequent first)."""
    mapping: dict[str, str] = {}
    used = set(reserved) | _BUILTIN_NAMES
    gen = _iter_idents()
    for nm in names_by_freq:
        while True:
            cand = next(gen)
            if cand not in used:
                used.add(cand)
                mapping[nm] = cand
                break
    return mapping


def _is_dunder(name: str) -> bool:
    return len(name) >= 4 and name.startswith("__") and name.endswith("__")


def _has_main_entry(tree: ast.Module) -> bool:
    for st in tree.body:
        if (
            isinstance(st, ast.If)
            and isinstance(st.test, ast.Compare)
            and isinstance(st.test.left, ast.Name)
            and st.test.left.id == "__name__"
        ):
            return True
    return False


def _strip_docstrings_and_annotations(tree: ast.Module, strip_annotations: bool) -> None:
    """Remove docstrings and (optionally) type annotations and __future__ annotations import."""

    def _drop_doc(body: list[ast.stmt]) -> list[ast.stmt]:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body = body[1:]
            if not body:
                body = [ast.Pass()]
        return body

    class Stripper(ast.NodeTransformer):
        def visit_Module(self, node: ast.Module) -> ast.Module:
            node.body = _drop_doc(node.body)
            new_body: list[ast.stmt] = []
            for st in node.body:
                if (
                    strip_annotations
                    and isinstance(st, ast.ImportFrom)
                    and st.module == "__future__"
                    and len(st.names) == 1
                    and st.names[0].name == "annotations"
                ):
                    continue
                res = self.visit(st)
                if res is not None:
                    new_body.append(res)
            node.body = new_body or [ast.Pass()]
            return node

        def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef:
            node.body = _drop_doc(node.body)
            self.generic_visit(node)
            if not node.body:
                node.body = [ast.Pass()]
            return node

        def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
            node.body = _drop_doc(node.body)
            if strip_annotations:
                node.returns = None
                for a in (
                    list(node.args.posonlyargs)
                    + list(node.args.args)
                    + list(node.args.kwonlyargs)
                ):
                    a.annotation = None
                if node.args.vararg:
                    node.args.vararg.annotation = None
                if node.args.kwarg:
                    node.args.kwarg.annotation = None
            self.generic_visit(node)
            if not node.body:
                node.body = [ast.Pass()]
            return node

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
            node.body = _drop_doc(node.body)
            if strip_annotations:
                node.returns = None
                for a in (
                    list(node.args.posonlyargs)
                    + list(node.args.args)
                    + list(node.args.kwonlyargs)
                ):
                    a.annotation = None
                if node.args.vararg:
                    node.args.vararg.annotation = None
                if node.args.kwarg:
                    node.args.kwarg.annotation = None
            self.generic_visit(node)
            if not node.body:
                node.body = [ast.Pass()]
            return node

        def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:
            if not strip_annotations:
                self.generic_visit(node)
                return node
            if node.value is None:
                return None
            new_assign = ast.Assign(targets=[node.target], value=node.value)
            ast.copy_location(new_assign, node)
            self.generic_visit(new_assign)
            return new_assign

    Stripper().visit(tree)


def _collect_all_kwarg_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg is not None:
                    names.add(kw.arg)
    return names


def _collect_scope_bindings(
    stmts: list[ast.stmt],
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Collect (bound_names, globals_decl, nonlocals_decl, dotted_imports) directly in this scope."""
    bound: set[str] = set()
    globals_decl: set[str] = set()
    nonlocals_decl: set[str] = set()
    dotted_imports: set[str] = set()

    def _walk_target(t: ast.AST) -> None:
        if isinstance(t, ast.Name):
            bound.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                _walk_target(e)
        elif isinstance(t, ast.Starred):
            _walk_target(t.value)

    def _walk_expr(e: ast.AST | None) -> None:
        if e is None:
            return
        if isinstance(e, ast.Lambda):
            for d in e.args.defaults:
                _walk_expr(d)
            for d in e.args.kw_defaults:
                _walk_expr(d)
            return
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # NamedExpr inside comprehensions binds in the enclosing scope!
            for n in ast.walk(e):
                if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                    bound.add(n.target.id)
            return
        if isinstance(e, ast.NamedExpr) and isinstance(e.target, ast.Name):
            bound.add(e.target.id)
            _walk_expr(e.value)
            return
        for child in ast.iter_child_nodes(e):
            _walk_expr(child)

    def _walk_stmts(body: list[ast.stmt]) -> None:
        for s in body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound.add(s.name)
                for d in s.decorator_list:
                    _walk_expr(d)
                for d in s.args.defaults:
                    _walk_expr(d)
                for d in s.args.kw_defaults:
                    _walk_expr(d)
                continue
            if isinstance(s, ast.ClassDef):
                bound.add(s.name)
                for d in s.decorator_list:
                    _walk_expr(d)
                for b in s.bases:
                    _walk_expr(b)
                for kw in s.keywords:
                    _walk_expr(kw.value)
                continue
            if isinstance(s, ast.Global):
                globals_decl.update(s.names)
                continue
            if isinstance(s, ast.Nonlocal):
                nonlocals_decl.update(s.names)
                continue
            if isinstance(s, ast.Import):
                for al in s.names:
                    if al.asname:
                        bound.add(al.asname)
                    elif "." in al.name:
                        dotted_imports.add(al.name.split(".", 1)[0])
                    else:
                        bound.add(al.name)
                continue
            if isinstance(s, ast.ImportFrom):
                for al in s.names:
                    if al.name == "*":
                        continue
                    bound.add(al.asname or al.name)
                continue
            if isinstance(s, ast.Assign):
                for t in s.targets:
                    _walk_target(t)
                _walk_expr(s.value)
                continue
            if isinstance(s, ast.AugAssign):
                _walk_target(s.target)
                _walk_expr(s.value)
                continue
            if isinstance(s, ast.AnnAssign):
                if s.simple:
                    _walk_target(s.target)
                _walk_expr(s.value)
                continue
            if isinstance(s, (ast.For, ast.AsyncFor)):
                _walk_target(s.target)
                _walk_expr(s.iter)
                _walk_stmts(s.body)
                _walk_stmts(s.orelse)
                continue
            if isinstance(s, (ast.With, ast.AsyncWith)):
                for item in s.items:
                    _walk_expr(item.context_expr)
                    if item.optional_vars is not None:
                        _walk_target(item.optional_vars)
                _walk_stmts(s.body)
                continue
            if isinstance(s, ast.Try):
                _walk_stmts(s.body)
                for h in s.handlers:
                    _walk_expr(h.type)
                    if h.name:
                        bound.add(h.name)
                    _walk_stmts(h.body)
                _walk_stmts(s.orelse)
                _walk_stmts(s.finalbody)
                continue
            if isinstance(s, ast.If):
                _walk_expr(s.test)
                _walk_stmts(s.body)
                _walk_stmts(s.orelse)
                continue
            if isinstance(s, ast.While):
                _walk_expr(s.test)
                _walk_stmts(s.body)
                _walk_stmts(s.orelse)
                continue
            if isinstance(s, ast.Delete):
                for t in s.targets:
                    _walk_target(t)
                continue
            # All other simple statements (Return, Expr, Raise, Assert, etc.)
            for child in ast.iter_child_nodes(s):
                _walk_expr(child)

    _walk_stmts(stmts)
    return bound, globals_decl, nonlocals_decl, dotted_imports


def _count_name_occurrences(node: ast.AST) -> Counter[str]:
    counts: Counter[str] = Counter()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            counts[n.id] += 1
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[n.name] += 1
        elif isinstance(n, ast.arg):
            counts[n.arg] += 1
        elif isinstance(n, ast.ExceptHandler) and n.name:
            counts[n.name] += 1
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            for nm in n.names:
                counts[nm] += 1
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                nm = al.asname or al.name.split(".", 1)[0]
                if nm != "*":
                    counts[nm] += 1
    return counts


def _minify_names(
    tree: ast.Module,
    *,
    preserve_globals: set[str],
    is_runtime: bool,
) -> None:
    kwarg_names = _collect_all_kwarg_names(tree) if is_runtime else set()

    # 1. Module-level bindings
    mod_bound, _, _, mod_dotted = _collect_scope_bindings(tree.body)
    has_star = any(
        isinstance(n, ast.ImportFrom) and any(al.name == "*" for al in n.names)
        for n in ast.walk(tree)
    )

    mod_preserve = set(preserve_globals) | mod_dotted | _BUILTIN_NAMES
    for nm in list(mod_bound):
        if _is_dunder(nm):
            mod_preserve.add(nm)
    if has_star:
        mod_preserve |= mod_bound

    # Count occurrences across the entire module for global frequency ranking
    mod_counts = _count_name_occurrences(tree)
    renameable_globals = sorted(
        (nm for nm in mod_bound if nm not in mod_preserve),
        key=lambda nm: (-mod_counts[nm], nm),
    )

    # Also reserve any free names referenced anywhere in module that aren't in renameable_globals
    all_referenced = set(mod_counts.keys())
    global_reserved = mod_preserve | (all_referenced - set(renameable_globals))
    global_map = _alloc_names(renameable_globals, global_reserved)

    def _rewrite_stmts(
        stmts: list[ast.stmt],
        env: dict[str, str],
        is_class_body: bool = False,
    ) -> None:
        for s in stmts:
            _rewrite_stmt(s, env, is_class_body=is_class_body)

    def _rewrite_expr(e: ast.AST | None, env: dict[str, str]) -> None:
        if e is None:
            return
        if isinstance(e, ast.Name):
            if e.id in env:
                e.id = env[e.id]
            return
        if isinstance(e, ast.Lambda):
            for d in e.args.defaults:
                _rewrite_expr(d, env)
            for d in e.args.kw_defaults:
                _rewrite_expr(d, env)
            _rewrite_lambda(e, env)
            return
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            _rewrite_comp(e, env)
            return
        for child in ast.iter_child_nodes(e):
            _rewrite_expr(child, env)

    def _rewrite_comp(
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
        outer_env: dict[str, str],
    ) -> None:
        # generators[0].iter is evaluated in outer_env
        if node.generators:
            _rewrite_expr(node.generators[0].iter, outer_env)
        # Collect target vars bound by comprehension generators
        comp_targets: set[str] = set()

        def _t(t: ast.AST) -> None:
            if isinstance(t, ast.Name):
                comp_targets.add(t.id)
            elif isinstance(t, (ast.Tuple, ast.List)):
                for el in t.elts:
                    _t(el)
            elif isinstance(t, ast.Starred):
                _t(t.value)

        for gen in node.generators:
            _t(gen.target)

        comp_counts = _count_name_occurrences(node)
        outer_refs = set(comp_counts.keys()) - comp_targets
        reserved = {outer_env.get(nm, nm) for nm in outer_refs} | _BUILTIN_NAMES
        to_rename = sorted(
            (nm for nm in comp_targets if not _is_dunder(nm)),
            key=lambda nm: (-comp_counts[nm], nm),
        )
        comp_map = _alloc_names(to_rename, reserved)
        inner_env = dict(outer_env)
        inner_env.update(comp_map)

        def _rw_in_comp(e: ast.AST | None) -> None:
            if e is None:
                return
            if isinstance(e, ast.NamedExpr):
                # Walrus target binds in outer_env, value in inner_env
                if isinstance(e.target, ast.Name) and e.target.id in outer_env:
                    e.target.id = outer_env[e.target.id]
                _rw_in_comp(e.value)
                return
            if isinstance(e, ast.Name):
                if e.id in inner_env:
                    e.id = inner_env[e.id]
                return
            if isinstance(e, ast.Lambda):
                for d in e.args.defaults:
                    _rw_in_comp(d)
                for d in e.args.kw_defaults:
                    _rw_in_comp(d)
                _rewrite_lambda(e, inner_env)
                return
            if isinstance(e, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                _rewrite_comp(e, inner_env)
                return
            for ch in ast.iter_child_nodes(e):
                _rw_in_comp(ch)

        for idx, gen in enumerate(node.generators):
            if idx > 0:
                _rw_in_comp(gen.iter)
            _rw_in_comp(gen.target)
            for cond in gen.ifs:
                _rw_in_comp(cond)
        if isinstance(node, ast.DictComp):
            _rw_in_comp(node.key)
            _rw_in_comp(node.value)
        else:
            _rw_in_comp(node.elt)

    def _rewrite_lambda(node: ast.Lambda, outer_env: dict[str, str]) -> None:
        all_args = (
            list(node.args.posonlyargs)
            + list(node.args.args)
            + list(node.args.kwonlyargs)
            + ([node.args.vararg] if node.args.vararg else [])
            + ([node.args.kwarg] if node.args.kwarg else [])
        )
        param_names = {a.arg for a in all_args}
        preserve_params = {a.arg for a in node.args.kwonlyargs}
        if is_runtime:
            preserve_params |= param_names & kwarg_names
        counts = _count_name_occurrences(node)
        outer_refs = set(counts.keys()) - param_names
        reserved = {outer_env.get(nm, nm) for nm in outer_refs} | preserve_params | _BUILTIN_NAMES
        to_rename = sorted(
            (nm for nm in param_names if nm not in preserve_params and not _is_dunder(nm)),
            key=lambda nm: (-counts[nm], nm),
        )
        lmap = _alloc_names(to_rename, reserved)
        for a in all_args:
            if a.arg in lmap:
                a.arg = lmap[a.arg]
        inner_env = dict(outer_env)
        for nm in preserve_params:
            inner_env.pop(nm, None)
        inner_env.update(lmap)
        _rewrite_expr(node.body, inner_env)

    def _rewrite_func(
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        outer_env: dict[str, str],
        is_method: bool,
    ) -> None:
        # Decorators and defaults are evaluated in outer_env
        for d in node.decorator_list:
            _rewrite_expr(d, outer_env)
        for d in node.args.defaults:
            _rewrite_expr(d, outer_env)
        for d in node.args.kw_defaults:
            _rewrite_expr(d, outer_env)

        if not is_method and node.name in outer_env:
            node.name = outer_env[node.name]

        all_args = (
            list(node.args.posonlyargs)
            + list(node.args.args)
            + list(node.args.kwonlyargs)
            + ([node.args.vararg] if node.args.vararg else [])
            + ([node.args.kwarg] if node.args.kwarg else [])
        )
        param_names = {a.arg for a in all_args}
        bound, g_decl, nl_decl, dotted = _collect_scope_bindings(node.body)
        own_locals = (param_names | bound) - g_decl - nl_decl

        preserve_locals = set(dotted)
        for nm in own_locals:
            if _is_dunder(nm):
                preserve_locals.add(nm)
        for a in node.args.kwonlyargs:
            preserve_locals.add(a.arg)
        if is_runtime:
            preserve_locals |= param_names & kwarg_names
            if not is_method and node.name == "install":
                preserve_locals |= param_names

        counts = _count_name_occurrences(node)
        # Outer/global/free names referenced anywhere inside this function (and its nested scopes)
        outer_refs = set(counts.keys()) - own_locals
        reserved = (
            {outer_env.get(nm, nm) for nm in outer_refs}
            | {global_map.get(nm, nm) for nm in g_decl}
            | {outer_env.get(nm, nm) for nm in nl_decl}
            | preserve_locals
            | _BUILTIN_NAMES
        )
        to_rename = sorted(
            (nm for nm in own_locals if nm not in preserve_locals),
            key=lambda nm: (-counts[nm], nm),
        )
        lmap = _alloc_names(to_rename, reserved)

        for a in all_args:
            if a.arg in lmap:
                a.arg = lmap[a.arg]

        inner_env = dict(outer_env)
        for nm in g_decl:
            if nm in global_map:
                inner_env[nm] = global_map[nm]
            else:
                inner_env.pop(nm, None)
        for nm in preserve_locals:
            inner_env.pop(nm, None)
        inner_env.update(lmap)

        _rewrite_stmts(node.body, inner_env, is_class_body=False)

    def _rewrite_stmt(s: ast.stmt, env: dict[str, str], is_class_body: bool = False) -> None:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _rewrite_func(s, env, is_method=is_class_body)
            return
        if isinstance(s, ast.ClassDef):
            for d in s.decorator_list:
                _rewrite_expr(d, env)
            for b in s.bases:
                _rewrite_expr(b, env)
            for kw in s.keywords:
                _rewrite_expr(kw.value, env)
            if not is_class_body and s.name in env:
                s.name = env[s.name]
            # Class body statements do not create a lexical closure for methods,
            # and class attributes must not be renamed.
            _rewrite_stmts(s.body, env, is_class_body=True)
            return
        if isinstance(s, ast.Global):
            s.names = [global_map.get(nm, nm) for nm in s.names]
            return
        if isinstance(s, ast.Nonlocal):
            s.names = [env.get(nm, nm) for nm in s.names]
            return
        if isinstance(s, ast.Import):
            if not is_class_body:
                for al in s.names:
                    bound_nm = al.asname or al.name
                    if "." not in al.name or al.asname:
                        if bound_nm in env:
                            al.asname = env[bound_nm]
            return
        if isinstance(s, ast.ImportFrom):
            if not is_class_body:
                for al in s.names:
                    if al.name == "*":
                        continue
                    bound_nm = al.asname or al.name
                    if bound_nm in env:
                        al.asname = env[bound_nm]
            return
        if isinstance(s, ast.Assign):
            _rewrite_expr(s.value, env)
            if not is_class_body:
                for t in s.targets:
                    _rewrite_expr(t, env)
            else:
                for t in s.targets:
                    if not isinstance(t, ast.Name):
                        _rewrite_expr(t, env)
            return
        if isinstance(s, ast.AugAssign):
            _rewrite_expr(s.value, env)
            if not is_class_body or not isinstance(s.target, ast.Name):
                _rewrite_expr(s.target, env)
            return
        if isinstance(s, ast.AnnAssign):
            _rewrite_expr(s.value, env)
            if not is_class_body or not isinstance(s.target, ast.Name):
                _rewrite_expr(s.target, env)
            return
        if isinstance(s, (ast.For, ast.AsyncFor)):
            _rewrite_expr(s.iter, env)
            _rewrite_expr(s.target, env)
            _rewrite_stmts(s.body, env, is_class_body=is_class_body)
            _rewrite_stmts(s.orelse, env, is_class_body=is_class_body)
            return
        if isinstance(s, ast.While):
            _rewrite_expr(s.test, env)
            _rewrite_stmts(s.body, env, is_class_body=is_class_body)
            _rewrite_stmts(s.orelse, env, is_class_body=is_class_body)
            return
        if isinstance(s, ast.If):
            _rewrite_expr(s.test, env)
            _rewrite_stmts(s.body, env, is_class_body=is_class_body)
            _rewrite_stmts(s.orelse, env, is_class_body=is_class_body)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                _rewrite_expr(item.context_expr, env)
                if item.optional_vars is not None:
                    _rewrite_expr(item.optional_vars, env)
            _rewrite_stmts(s.body, env, is_class_body=is_class_body)
            return
        if isinstance(s, ast.Try):
            _rewrite_stmts(s.body, env, is_class_body=is_class_body)
            for h in s.handlers:
                _rewrite_expr(h.type, env)
                if h.name and h.name in env:
                    h.name = env[h.name]
                _rewrite_stmts(h.body, env, is_class_body=is_class_body)
            _rewrite_stmts(s.orelse, env, is_class_body=is_class_body)
            _rewrite_stmts(s.finalbody, env, is_class_body=is_class_body)
            return
        for child in ast.iter_child_nodes(s):
            _rewrite_expr(child, env)

    _rewrite_stmts(tree.body, dict(global_map), is_class_body=False)


def _unparse_1space(tree: ast.Module) -> str:
    """Unparse AST using 1-space indentation."""
    ast.fix_missing_locations(tree)
    Unparser = getattr(ast, "_Unparser", None)
    if Unparser is not None and hasattr(Unparser, "fill"):
        class _CompactUnparser(Unparser):
            def fill(self, text: str = "") -> None:
                self.maybe_newline()
                self.write(" " * self._indent + text)

        return _CompactUnparser().visit(tree) + "\n"
    # Fallback if _Unparser is unavailable
    lines = ast.unparse(tree).splitlines()
    out: list[str] = []
    for ln in lines:
        stripped = ln.lstrip(" ")
        n = len(ln) - len(stripped)
        out.append(" " * (n // 4) + stripped)
    return "\n".join(out) + "\n"


def compact_python(
    src: str,
    *,
    preserve_globals: set[str] | None = None,
    is_runtime: bool = False,
) -> str:
    """Compact Python source code: minify names by frequency, strip comments/docs, 1-space indent."""
    tree = ast.parse(src)
    _strip_docstrings_and_annotations(tree, strip_annotations=is_runtime)

    pres = set(preserve_globals or ())
    if is_runtime:
        pres |= {"install", "RT", "RTError", "ABI_TRIPLET"}
    else:
        pres |= {"_LMAP"}
        if _has_main_entry(tree):
            pres |= {"f_main", "main"}
        else:
            # Library module without entry point: preserve all exported function names
            for st in tree.body:
                if isinstance(st, ast.FunctionDef):
                    pres.add(st.name)

    _minify_names(tree, preserve_globals=pres, is_runtime=is_runtime)
    return _unparse_1space(tree)

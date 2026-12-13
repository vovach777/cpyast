"""cpyast command line. `python -m cpyast` or `python3 cpyast.py`."""

from __future__ import annotations

import ast
import base64
import importlib.util
import json
import os
import signal
import sys
import tempfile
import traceback

from cpyast.compile import CError, compile_c, compile_files, make_standalone
from cpyast.preprocess import PP, PreprocessError, preprocess
from cpyast.rt import ABI_TRIPLET, RT, RTError, install

VERSION = "0.1"

HELP_TEXT = f"""usage: cpyast [options] file.c ... [-o out.py] [-- program args]

Input / output:
  file.c ...                Input C source file(s); '-' reads from stdin
  -o FILE                   Write generated Python to FILE (default: stdout)
  --run                     Compile and run immediately (pass args after '--')
  -E                        Preprocess only
  --src NAME                Source filename for diagnostics when reading stdin

Safety / sanitizer modes (default: fast mode, memory checks OFF):
  -fsanitize=address        Enable ASan/LSan memory checks (alias: --asan)
  --asan                    Alias for -fsanitize=address
  --no-asan                 Disable memory checks (default, kept for compatibility)
  -ftrapv                   Trap signed integer overflow and invalid shifts (alias: --trap)
  --trap                    Alias for -ftrapv

Optimization (default: -O0):
  -O0                       No post-passes (default)
  -O, -O1                   Hoist typed memoryviews (opt_views, --no-asan only)
  -O2                       List promotion + inlining + view hoisting (opt_list + opt_views)
  -Os                       Size-oriented -O2 (inline only single-call & trivial bodies)
  --no-inline               Disable function inlining in -O2 / -Os

Target & memory options:
  --float-eval=float|double Floating-point evaluation precision (default: float)
  -mlong=32|64              Size of C 'long' in bits (default: 64)
  --heap=MiB                Accepted with warning (bytearray heap grows on demand)
  --stack=MiB               Accepted with warning (bytearray heap grows on demand)
  --mem-reserve=MiB         Accepted with warning (bytearray heap grows on demand)

Preprocessor & diagnostics:
  -D NAME[=VAL]             Define preprocessor macro (attached or separated)
  -U NAME                   Undefine preprocessor macro
  -I DIR                    Add include search directory
  -Wall, --pedantic, -Werror Accepted for compatibility

Output style & modules:
  --standalone              Embed runtime in generated Python file (default, compatibility)
  --use-rt                  Import external cpyast.rt instead of embedding runtime
  --compact                 Minify names by frequency, 1-space indent (incl. embedded runtime)
  --strip, --line-buffered, --indent=N
                            Accepted for CLI compatibility
  -c, --mod NAME, --emit-rt Reserved for separate module linking (not yet implemented)

Info:
  -h, --help                Show this help and exit
  --version                 Show version and ABI triplet ({ABI_TRIPLET})
"""


def _load_research_pass(mod_name: str):
    """Load opt_list or opt_views from research/argon/opt_list if present."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.normpath(os.path.join(here, "..", "..", "research", "argon", "opt_list", f"{mod_name}.py"))
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location(f"_cpyast_{mod_name}", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _apply_opt_passes(
    py_code: str,
    opt_level: int,
    no_inline: bool,
    static_fns: set[str] | None = None,
    opt_size: bool = False,
) -> tuple[str, ast.Module | None]:
    if opt_level <= 0:
        return py_code, None
    opt_views = _load_research_pass("opt_views")
    opt_list = _load_research_pass("opt_list") if opt_level >= 2 else None
    if opt_level >= 2 and opt_list is None and opt_views is None:
        return py_code, None
    if opt_level == 1 and opt_views is None:
        return py_code, None

    with tempfile.TemporaryDirectory(prefix="cpyast_opt_") as td:
        cur = os.path.join(td, "in.py")
        with open(cur, "w", encoding="utf-8") as f:
            f.write(py_code)
        if opt_level >= 2 and opt_list is not None:
            nxt = os.path.join(td, "list.py")
            with open(cur, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            if not no_inline:
                tree, _ = opt_list.inline_pass(tree, static_fns=static_fns, opt_size=opt_size)
            opt_list.promote_lists_module(tree, static_fns=static_fns)
            ast.fix_missing_locations(tree)
            with open(nxt, "w", encoding="utf-8") as f:
                f.write(ast.unparse(tree) + "\n")
            cur = nxt
        if opt_views is not None:
            nxt = os.path.join(td, "views.py")
            opt_views.optimize_file(cur, nxt, quiet=True)
            cur = nxt
        with open(cur, encoding="utf-8") as f:
            out_code = f.read()
        if not out_code.endswith("\n"):
            out_code += "\n"
        return out_code, ast.parse(out_code)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--json":
        return _json_main()
    return _cli(argv)


def _cli(argv: list[str]) -> int:
    defines: list[str] = []
    undefs: list[str] = []
    includes: list[str] = []
    files: list[str] = []
    out: str | None = None
    src_name: str | None = None
    run = False
    standalone = True  # Amalgamation (embedded cpyast.rt) by default; --use-rt disables
    compact = False
    line_buffered = False
    trap = False
    asan = False  # Fast mode by default; -fsanitize=address / --asan enables checks
    preprocess_only = False
    mlong = 64
    float_eval = "float"
    opt_level = 0
    opt_size = False
    no_inline = False
    program_args: list[str] = []

    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            program_args = argv[i + 1 :]
            break
        if a in ("-h", "--help"):
            sys.stdout.write(HELP_TEXT)
            return 0
        if a == "--version":
            sys.stdout.write(f"cpyast {VERSION} (ABI: {ABI_TRIPLET})\n")
            return 0
        if a == "-":
            files.append("-")
        elif a == "--run":
            run = True
        elif a == "--standalone":
            standalone = True
        elif a == "--use-rt":
            standalone = False
        elif a == "-E":
            preprocess_only = True
        elif a in ("-ftrapv", "--trap"):
            trap = True
        elif a in ("-fsanitize=address", "--asan"):
            asan = True
        elif a == "--no-asan":
            asan = False
        elif a == "-O0":
            opt_level = 0
            opt_size = False
        elif a in ("-O", "-O1"):
            opt_level = 1
            opt_size = False
        elif a == "-O2":
            opt_level = 2
            opt_size = False
        elif a == "-Os":
            opt_level = 2
            opt_size = True
        elif a == "--no-inline":
            no_inline = True
        elif a == "--src":
            if i + 1 >= len(argv):
                sys.stderr.write("cpyast: error: missing argument after '--src' (try --help)\n")
                return 2
            i += 1
            src_name = argv[i]
        elif a.startswith("-mlong="):
            val = a.split("=", 1)[1]
            if val not in ("32", "64"):
                sys.stderr.write(f"cpyast: error: invalid -mlong value '{val}' (expected 32 or 64)\n")
                return 2
            mlong = int(val)
        elif a.startswith("--float-eval="):
            float_eval = a.split("=", 1)[1]
            if float_eval not in ("float", "double"):
                sys.stderr.write("cpyast: error: --float-eval must be 'float' or 'double'\n")
                return 2
        elif a.startswith("--heap=") or a.startswith("--stack=") or a.startswith("--mem-reserve="):
            opt_nm, val = a.split("=", 1)
            if not val.isdigit() or (opt_nm != "--mem-reserve" and int(val) < 1):
                sys.stderr.write(f"cpyast: error: invalid value for {opt_nm}: '{val}'\n")
                return 2
            sys.stderr.write(f"cpyast: warning: {opt_nm} ignored (bytearray heap grows on demand)\n")
        elif a == "--compact":
            compact = True
        elif a == "--line-buffered":
            line_buffered = True
        elif a in ("-Wall", "--pedantic", "-Werror", "--Werror", "--strip"):
            pass
        elif a.startswith("--indent="):
            val = a.split("=", 1)[1]
            if not val.isdigit() or int(val) < 1:
                sys.stderr.write(f"cpyast: error: invalid --indent value '{val}'\n")
                return 2
        elif a in ("-c", "--emit-rt"):
            sys.stderr.write(f"cpyast: error: '{a}' is not yet implemented\n")
            return 1
        elif a == "--mod":
            if i + 1 >= len(argv):
                sys.stderr.write("cpyast: error: missing argument after '--mod' (try --help)\n")
                return 2
            sys.stderr.write("cpyast: error: '--mod' is not yet implemented\n")
            return 1
        elif a == "-o" or (a.startswith("-o") and len(a) > 2):
            if a == "-o":
                if i + 1 >= len(argv):
                    sys.stderr.write("cpyast: error: missing argument after '-o' (try --help)\n")
                    return 2
                i += 1
                out = argv[i]
            else:
                out = a[2:]
        elif a.startswith("-D"):
            if len(a) == 2:
                if i + 1 >= len(argv):
                    sys.stderr.write("cpyast: error: missing argument after '-D' (try --help)\n")
                    return 2
                i += 1
                spec = argv[i]
            else:
                spec = a[2:]
            defines.append(spec)
        elif a.startswith("-U"):
            if len(a) == 2:
                if i + 1 >= len(argv):
                    sys.stderr.write("cpyast: error: missing argument after '-U' (try --help)\n")
                    return 2
                i += 1
                spec = argv[i]
            else:
                spec = a[2:]
            undefs.append(spec)
        elif a.startswith("-I"):
            if len(a) == 2:
                if i + 1 >= len(argv):
                    sys.stderr.write("cpyast: error: missing argument after '-I' (try --help)\n")
                    return 2
                i += 1
                spec = argv[i]
            else:
                spec = a[2:]
            includes.append(spec)
        elif a.startswith("-"):
            sys.stderr.write(f"cpyast: error: unknown option '{a}' (try --help)\n")
            return 2
        else:
            files.append(a)
        i += 1

    if not files:
        sys.stderr.write("cpyast: error: no input files (try --help)\n")
        return 2

    units: list[tuple[str, str]] = []
    for fn in files:
        if fn == "-":
            raw = sys.stdin.buffer.read()
            try:
                src_text = raw.decode("utf-8")
            except UnicodeDecodeError:
                src_text = raw.decode("latin-1")
            disp = src_name or "<stdin>"
            units.append((src_text if src_text.endswith("\n") else src_text + "\n", disp))
        else:
            try:
                src_text = open(fn, encoding="utf-8").read()
            except UnicodeDecodeError:
                src_text = open(fn, encoding="latin-1").read()
            except OSError as e:
                sys.stderr.write(f"cpyast: error: {e}\n")
                return 1
            units.append((src_text if src_text.endswith("\n") else src_text + "\n", fn))

    if preprocess_only:
        parts = []
        for src_text, fn in units:
            pp = PP(mlong=mlong, includes=includes)
            for d in defines:
                pp.define_cli(d)
            for u in undefs:
                pp.undef_cli(u)
            try:
                parts.append(preprocess(src_text, fn, pp, keep_lines=False))
            except PreprocessError as e:
                sys.stderr.write(str(e) + "\n")
                return 1
        text = "\n".join(parts)
        if out:
            with open(out, "w", encoding="utf-8") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
        return 0

    try:
        compiled = compile_files(
            units,
            mlong=mlong,
            include_dirs=includes,
            defines=defines,
            undefs=undefs,
            trap=trap,
            asan=asan,
            float_eval=float_eval,
            standalone=False,
            line_buffered=line_buffered,
        )
    except CError as e:
        sys.stderr.write(str(e) + "\n")
        return 1

    py_text = compiled.python
    py_mod = compiled.module
    if opt_level >= 1 and not asan:
        py_text, opt_mod = _apply_opt_passes(
            py_text, opt_level, no_inline, static_fns=compiled.static_functions, opt_size=opt_size
        )
        if opt_mod is not None:
            py_mod = opt_mod
    if compact:
        from .compact import compact_python

        pres = {compiled.main_py} if compiled.main_py else None
        py_text = compact_python(py_text, preserve_globals=pres, is_runtime=False)
        py_mod = ast.parse(py_text)
    if standalone:
        py_text = make_standalone(py_text, compact=compact)

    if not run:
        if out:
            with open(out, "w", encoding="utf-8") as f:
                f.write(py_text)
        else:
            sys.stdout.write(py_text)
        return 0

    if compiled.main_py is None:
        sys.stderr.write(f"{units[0][1]}:1:1: error: no main\n")
        return 1

    rc, _, _ = execute(
        py_text,
        compiled.main_py,
        compiled.main_params,
        stdin=b"",
        stdin_stream=sys.stdin.buffer,
        argv=[units[0][1], *program_args],
        trap=trap,
        asan=asan,
        mlong=mlong,
        module=py_mod,
        capture=False,
        line_buffered=True if line_buffered else None,
    )
    return rc


def execute(
    python: str,
    main_py: str,
    main_params: int,
    *,
    stdin: bytes,
    argv: list[str],
    trap: bool,
    asan: bool,
    mlong: int,
    timeout: float | None = None,
    module: ast.Module | None = None,
    stdin_stream: object | None = None,
    capture: bool = True,
    line_buffered: bool | None = None,
) -> tuple[int, bytes, bytes]:
    rt = RT()
    rt.reset(
        stdin=stdin,
        argv=argv or ["prog"],
        trap=trap,
        asan=asan,
        mlong=mlong,
        line_buffered=line_buffered,
        capture=capture,
    )
    rt._stdin_stream = stdin_stream
    install(rt)
    sys.modules["cpyast_rt"] = rt
    ns: dict = {"_rt": rt, "__name__": "cpyast_mod"}

    def _alarm(signum, frame):  # noqa: ARG001
        raise TimeoutError("time limit")

    armed = False
    if timeout:
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(max(1, int(timeout)))
        armed = True
    try:
        code = compile(module if module is not None else python, "<cpyast>", "exec")
        exec(code, ns)
        fn = ns.get(main_py)
        if fn is None:
            return 1, b"", f"runtime error: {main_py} was not generated\n".encode()
        if main_params >= 2:
            rc = fn(len(rt._argv_strs), rt.make_argv())
        elif main_params == 1:
            rc = fn(len(rt._argv_strs))
        else:
            rc = fn()
        if rc is None:
            rc = 0
        rc = int(rc)
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except KeyboardInterrupt:
        rc = 130
    except RTError as e:
        rc = 1
        rt._stdio.write_stderr((e.message + "\n").encode())
    except ZeroDivisionError as e:
        rc = 1
        file, line, func = rt.locate_tb(e.__traceback__)
        rt._stdio.write_stderr(f"{file}:{line}: in {func}(): runtime error: division by zero\n".encode())
    except ValueError as e:
        fault = rt.mem_fault(e)
        if fault:
            rc = 1
            file, line, func = rt.locate_tb(e.__traceback__)
            rt._stdio.write_stderr(f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode())
        elif "shift" in str(e):
            rc = 1
            file, line, func = rt.locate_tb(e.__traceback__)
            rt._stdio.write_stderr(f"{file}:{line}: in {func}(): runtime error: shift exponent out of range\n".encode())
        else:
            rt._stdio.write_stderr((f"internal: {type(e).__name__}: {e}\n" + traceback.format_exc()).encode())
    except (IndexError, AttributeError, TypeError) as e:
        fault = rt.mem_fault(e)
        rc = 1
        if fault:
            file, line, func = rt.locate_tb(e.__traceback__)
            rt._stdio.write_stderr(f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode())
        else:
            rt._stdio.write_stderr((f"internal: {type(e).__name__}: {e}\n" + traceback.format_exc()).encode())
    except TimeoutError:
        rc = 124
        rt._stdio.write_stderr(b"time limit\n")
    except Exception as e:
        rc = 1
        rt._stdio.write_stderr((f"internal: {type(e).__name__}: {e}\n" + traceback.format_exc()).encode())
    finally:
        if armed:
            signal.alarm(0)
        rt.close_files()
    leaks = rt.leaks()
    if leaks:
        rt._stdio.write_stderr((leaks + "\n").encode())
    return rc, bytes(rt.out), bytes(rt.err)


def _json_main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as e:
        sys.stdout.write(json.dumps({"ok": False, "compileError": f"bad request: {e}"}))
        return 0
    source = str(req.get("source") or "")
    filename = str(req.get("filename") or "input.c")
    mlong = 32 if int(req.get("mlong") or 64) == 32 else 64
    trap = bool(req.get("trap"))
    if "asan" in req:
        asan = bool(req.get("asan"))
    elif "noAsan" in req:
        asan = not bool(req.get("noAsan"))
    else:
        asan = False
    defines = list(req.get("defines") or [])
    float_eval = str(req.get("floatEval") or "float")
    if float_eval not in ("float", "double"):
        float_eval = "float"
    try:
        compiled = compile_c(
            source, filename, mlong=mlong, defines=defines, trap=trap, asan=asan, float_eval=float_eval
        )
    except CError as e:
        sys.stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "compileError": str(e),
                    "python": "",
                    "functions": [],
                }
            )
        )
        return 0
    result: dict = {
        "ok": True,
        "python": compiled.python,
        "functions": compiled.functions,
        "main": compiled.main_py,
        "mainParams": compiled.main_params,
        "preprocessed": compiled.preprocessed if req.get("preprocess") else "",
    }
    if req.get("run"):
        raw_in = req.get("stdinB64") or ""
        try:
            stdin = base64.b64decode(raw_in) if raw_in else b""
        except Exception:
            stdin = b""
        if compiled.main_py is None:
            result["ok"] = False
            result["compileError"] = f"{filename}:1:1: error: no main"
        else:
            rc, out_b, err_b = execute(
                compiled.python,
                compiled.main_py,
                compiled.main_params,
                stdin=stdin,
                argv=[filename, *list(req.get("argv") or [])],
                trap=trap,
                asan=asan,
                mlong=mlong,
                timeout=float(req.get("timeout") or 4),
                module=compiled.module,
            )
            result["exitCode"] = rc
            result["stdoutB64"] = base64.b64encode(out_b).decode()
            result["stderr"] = err_b.decode("latin1", "replace")
            if rc != 0 and not result["stderr"]:
                result["ok"] = False
    sys.stdout.write(json.dumps(result))
    return 0

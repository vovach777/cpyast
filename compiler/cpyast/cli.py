"""cpyast command line. `python -m cpyast` or `python3 cpyast.py`."""

from __future__ import annotations

import ast
import base64
import json
import signal
import sys
import traceback

from cpyast.compile import CError, compile_c, compile_files
from cpyast.preprocess import PP, PreprocessError, preprocess
from cpyast.rt import RT, RTError, install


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
    run = False
    standalone = False
    trap = False
    asan = True
    preprocess_only = False
    mlong = 64
    float_eval = "float"
    program_args: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            program_args = argv[i + 1 :]
            break
        if a == "--run":
            run = True
        elif a == "--standalone":
            standalone = True
        elif a == "-E":
            preprocess_only = True
        elif a == "--trap":
            trap = True
        elif a == "--no-asan":
            asan = False
        elif a == "--asan":
            asan = True
        elif a.startswith("-mlong="):
            mlong = 32 if a.split("=", 1)[1] == "32" else 64
        elif a.startswith("--float-eval="):
            float_eval = a.split("=", 1)[1]
            if float_eval not in ("float", "double"):
                sys.stderr.write("cpyast: --float-eval=float or --float-eval=double\n")
                return 2
        elif a == "-o":
            i += 1
            out = argv[i]
        elif a.startswith("-D"):
            spec = a[2:] if len(a) > 2 else argv[i + 1]
            if len(a) == 2:
                i += 1
            defines.append(spec)
        elif a.startswith("-U"):
            spec = a[2:] if len(a) > 2 else argv[i + 1]
            if len(a) == 2:
                i += 1
            undefs.append(spec)
        elif a.startswith("-I"):
            spec = a[2:] if len(a) > 2 else argv[i + 1]
            if len(a) == 2:
                i += 1
            includes.append(spec)
        elif a.startswith("-"):
            sys.stderr.write(f"cpyast: unknown option {a}\n")
            return 2
        else:
            files.append(a)
        i += 1
    if not files:
        sys.stderr.write(
            "usage: python3 cpyast.py [--run] [--standalone] [-E] [--trap] [--no-asan] [-mlong=32|64]\n"
            "                         [--float-eval=float|double]\n"
            "                         [-D NAME[=V]] [-U NAME] [-I DIR] file.c [-o out.py] [-- args]\n"
        )
        return 2
    units: list[tuple[str, str]] = []
    for fn in files:
        try:
            src_text = open(fn, encoding="utf-8").read()
        except UnicodeDecodeError:
            src_text = open(fn, encoding="latin-1").read()
        except OSError as e:
            sys.stderr.write(f"cpyast: {e}\n")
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
            standalone=standalone,
        )
    except CError as e:
        sys.stderr.write(str(e) + "\n")
        return 1
    if not run:
        text = compiled.python
        if out:
            with open(out, "w", encoding="utf-8") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
        return 0
    if compiled.main_py is None:
        sys.stderr.write(f"{files[0]}: error: no main\n")
        return 1
    # Do not drain stdin here. A pipe that never closes (timeout, a parent
    # that keeps the write end) used to block before main even if the program
    # never calls getchar. Bytes are pulled on the first getchar/fread.
    stdin_stream = None if sys.stdin.isatty() else sys.stdin.buffer
    rc, out_b, err_b = execute(
        compiled.python,
        compiled.main_py,
        compiled.main_params,
        stdin=b"",
        stdin_stream=stdin_stream,
        argv=[files[0], *program_args],
        trap=trap,
        asan=asan,
        mlong=mlong,
        module=compiled.module,
    )
    if out_b:
        sys.stdout.buffer.write(out_b)
        sys.stdout.buffer.flush()
    if err_b:
        sys.stderr.buffer.write(err_b)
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
) -> tuple[int, bytes, bytes]:
    rt = RT()
    rt.reset(stdin=stdin, argv=argv or ["prog"], trap=trap, asan=asan, mlong=mlong)
    rt._stdin_stream = stdin_stream
    install(rt)
    # install() returns the existing module if one was already stored — force this one.
    sys.modules["cpyast_rt"] = rt
    # Not "__main__": the generated module runs itself only when launched as a script.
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
    except RTError as e:
        rc = 1
        rt.err += (e.message + "\n").encode()
    except ZeroDivisionError as e:
        rc = 1
        file, line, func = rt.locate_tb(e.__traceback__)
        rt.err += f"{file}:{line}: in {func}(): runtime error: division by zero\n".encode()
    except ValueError as e:
        fault = rt.mem_fault(e)
        if fault:
            rc = 1
            file, line, func = rt.locate_tb(e.__traceback__)
            rt.err += f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode()
        elif "shift" in str(e):
            rc = 1
            file, line, func = rt.locate_tb(e.__traceback__)
            rt.err += f"{file}:{line}: in {func}(): runtime error: shift exponent out of range\n".encode()
        else:
            rc = 1
            rt.err += f"internal: {type(e).__name__}: {e}\n".encode()
            rt.err += traceback.format_exc().encode()
    except (IndexError, AttributeError, TypeError) as e:
        fault = rt.mem_fault(e)
        rc = 1
        if fault:
            file, line, func = rt.locate_tb(e.__traceback__)
            rt.err += f"{file}:{line}: in {func}(): runtime error: {fault}\n".encode()
        else:
            rt.err += f"internal: {type(e).__name__}: {e}\n".encode()
            rt.err += traceback.format_exc().encode()
    except TimeoutError:
        rc = 124
        rt.err += b"time limit\n"
    except Exception as e:
        rc = 1
        rt.err += f"internal: {type(e).__name__}: {e}\n".encode()
        rt.err += traceback.format_exc().encode()
    finally:
        if armed:
            signal.alarm(0)
        rt.close_files()
    leaks = rt.leaks()
    if leaks:
        rt.err += (leaks + "\n").encode()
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
    asan = not bool(req.get("noAsan"))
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

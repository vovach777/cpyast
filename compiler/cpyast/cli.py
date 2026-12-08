"""cpyast command line. `python -m cpyast` or `python3 cpyast.py`."""

from __future__ import annotations

import ast
import base64
import json
import signal
import sys
import traceback

from cpyast.compile import CError, compile_c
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
    trap = False
    asan = True
    mlong = 64
    program_args: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            program_args = argv[i + 1 :]
            break
        if a == "--run":
            run = True
        elif a == "--trap":
            trap = True
        elif a == "--no-asan":
            asan = False
        elif a == "--asan":
            asan = True
        elif a.startswith("-mlong="):
            mlong = 32 if a.split("=", 1)[1] == "32" else 64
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
            "usage: python3 cpyast.py [--run] [--trap] [--no-asan] [-mlong=32|64]\n"
            "                         [-D NAME[=V]] [-U NAME] [-I DIR] file.c [-o out.py] [-- args]\n"
        )
        return 2
    chunks = []
    for fn in files:
        try:
            src = open(fn, encoding="utf-8").read()
        except OSError as e:
            sys.stderr.write(f"cpyast: {e}\n")
            return 1
        chunks.append(src if src.endswith("\n") else src + "\n")
    source = "\n".join(chunks)
    try:
        compiled = compile_c(
            source,
            files[0],
            mlong=mlong,
            include_dirs=includes,
            defines=defines,
            undefs=undefs,
            trap=trap,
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
    stdin = sys.stdin.buffer.read() if not sys.stdin.isatty() else b""
    # When stdin is a pipe we already consumed it. When it is a tty, leave it empty
    # unless the user redirects. Interactive getchar is not required for the bench.
    rc, out_b, err_b = execute(
        compiled.python,
        compiled.main_py,
        compiled.main_params,
        stdin=stdin,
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
) -> tuple[int, bytes, bytes]:
    rt = RT()
    rt.reset(stdin=stdin, argv=argv or ["prog"], trap=trap, asan=asan, mlong=mlong)
    install(rt)
    # install() returns the existing module if one was already stored — force this one.
    sys.modules["cpyast_rt"] = rt
    ns: dict = {"_rt": rt, "__name__": "__main__"}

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
        text = str(e)
        if "shift" in text:
            rc = 1
            file, line, func = rt.locate_tb(e.__traceback__)
            rt.err += f"{file}:{line}: in {func}(): runtime error: shift exponent out of range\n".encode()
        else:
            rc = 1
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
    try:
        compiled = compile_c(source, filename, mlong=mlong, defines=defines, trap=trap)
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

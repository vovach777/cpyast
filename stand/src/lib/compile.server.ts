import { spawn } from "node:child_process";
import type { CompileRequest, CompileResult } from "@/lib/compile-types";

export type { CompileRequest, CompileResult };

const MAX_SRC = 80_000;
const MAX_IN = 200_000;
const MAX_OUT = 200_000;

export function compileSource(req: CompileRequest): Promise<CompileResult> {
  const payload = JSON.stringify({
    source: String(req.source ?? "").slice(0, MAX_SRC),
    filename: "input.c",
    run: Boolean(req.run),
    trap: Boolean(req.trap),
    noAsan: Boolean(req.noAsan),
    mlong: Number(req.mlong) === 32 ? 32 : 64,
    stdinB64: Buffer.from(String(req.stdin ?? "").slice(0, MAX_IN), "utf8").toString("base64"),
    timeout: 3,
    preprocess: false,
  });

  return new Promise((resolve) => {
    const child = spawn("python3", ["/workspace/cpyast.py", "--json"], {
      cwd: "/workspace",
    });
    const out: Buffer[] = [];
    const err: Buffer[] = [];
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
    }, 8000);
    child.stdout.on("data", (chunk: Buffer) => out.push(chunk));
    child.stderr.on("data", (chunk: Buffer) => err.push(chunk));
    child.on("error", (e) => {
      clearTimeout(timer);
      resolve(fail(e.message));
    });
    child.on("close", () => {
      clearTimeout(timer);
      const text = Buffer.concat(out).toString("utf8");
      if (!text) {
        resolve(fail(Buffer.concat(err).toString("utf8") || "компилятор ничего не вернул"));
        return;
      }
      try {
        const parsed = JSON.parse(text) as {
          ok?: boolean;
          python?: string;
          compileError?: string;
          exitCode?: number;
          stdoutB64?: string;
          stderr?: string;
          functions?: string[];
        };
        let stdout = "";
        if (parsed.stdoutB64) {
          stdout = Buffer.from(parsed.stdoutB64, "base64").toString("latin1");
        }
        resolve({
          ok: Boolean(parsed.ok),
          python: String(parsed.python ?? "").slice(0, MAX_OUT),
          compileError: String(parsed.compileError ?? ""),
          exitCode: typeof parsed.exitCode === "number" ? parsed.exitCode : null,
          stdout: stdout.slice(0, MAX_OUT),
          stderr: String(parsed.stderr ?? "").slice(0, MAX_OUT),
          functions: Array.isArray(parsed.functions) ? parsed.functions : [],
        });
      } catch {
        resolve(fail("ответ компилятора не разобрался"));
      }
    });
    child.stdin.write(payload);
    child.stdin.end();
  });
}

function fail(message: string): CompileResult {
  return {
    ok: false,
    python: "",
    compileError: message,
    exitCode: null,
    stdout: "",
    stderr: "",
    functions: [],
  };
}

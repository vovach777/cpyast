import { createFileRoute } from "@tanstack/react-router";
import { createServerFn, useServerFn } from "@tanstack/react-start";
import { Play } from "lucide-react";
import { useState } from "react";
import type { CompileRequest, CompileResult } from "@/lib/compile-types";

const compileFn = createServerFn({ method: "POST" })
  .validator((data: CompileRequest) => data)
  .handler(async ({ data }) => {
    const { compileSource } = await import("@/lib/compile.server");
    return compileSource(data);
  });

export const Route = createFileRoute("/")({ component: Home });

const SAMPLES: { id: string; label: string; trap?: boolean; source: string }[] = [
  {
    id: "hi",
    label: "Привет",
    source: `#include <stdio.h>
int main(void) {
    printf("hello %d\\n", 40 + 2);
    return 0;
}
`,
  },
  {
    id: "fib",
    label: "Рекурсия",
    source: `#include <stdio.h>
int fib(int n) {
    if (n < 2) return n;
    return fib(n - 1) + fib(n - 2);
}
int main(void) {
    printf("%d\\n", fib(12));
    return 0;
}
`,
  },
  {
    id: "ring",
    label: "Беззнаковые",
    source: `#include <stdio.h>
int main(void) {
    unsigned int u = 0;
    u--;
    printf("%u\\n", u);
    printf("%u\\n", 0xFFFFFFFFu + 1u);
    return 0;
}
`,
  },
  {
    id: "mem",
    label: "Память",
    source: `#include <stdio.h>
#include <stdlib.h>
int main(void) {
    int a[4];
    int i;
    for (i = 0; i < 4; i++) a[i] = i * 10;
    int *p = malloc(sizeof(int));
    *p = a[3] + 2;
    printf("%d\\n", *p);
    free(p);
    return 0;
}
`,
  },
  {
    id: "trap",
    label: "Ловушка",
    trap: true,
    source: `#include <stdio.h>
int main(void) {
    int a = 2000000000;
    /* промежуточное переполнение, результат влезает */
    int b = (a + a) / 2;
    printf("%d\\n", b);
    return 0;
}
`,
  },
  {
    id: "asan",
    label: "Граница",
    source: `#include <stdlib.h>
int main(void) {
    int *p = malloc(sizeof(int));
    p[2] = 1;
    free(p);
    return 0;
}
`,
  },
];

function Home() {
  const run = useServerFn(compileFn);
  const [sample, setSample] = useState(SAMPLES[0].id);
  const [source, setSource] = useState(SAMPLES[0].source);
  const [trap, setTrap] = useState(false);
  const [asan, setAsan] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CompileResult | null>(null);
  const [fault, setFault] = useState("");

  async function go(execute: boolean) {
    setBusy(true);
    setFault("");
    try {
      const next = await run({
        data: {
          source,
          run: execute,
          trap,
          noAsan: !asan,
          mlong: 64,
          stdin: "",
        },
      });
      setResult(next);
    } catch (e) {
      setFault(e instanceof Error ? e.message : "не удалось вызвать компилятор");
    } finally {
      setBusy(false);
    }
  }

  function pick(id: string) {
    const found = SAMPLES.find((s) => s.id === id);
    if (!found) return;
    setSample(id);
    setSource(found.source);
    setTrap(Boolean(found.trap));
    setResult(null);
    setFault("");
  }

  const compileError = result?.compileError || fault;
  const ran = result?.exitCode !== null && result?.exitCode !== undefined;

  return (
    <main className="mx-auto flex min-h-screen max-w-6xl flex-col px-4 pb-10 pt-5">
      <header className="flex flex-col gap-3 border-b border-line pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="font-mono text-xs tracking-widest text-accent">C99 → PYTHON AST</p>
          <h1 className="font-sans text-4xl leading-none text-fg">cpyast</h1>
        </div>
        <p className="max-w-md text-sm leading-relaxed text-muted">
          Знаковые остаются обычным Python <span className="font-mono text-fg">int</span>. Беззнаковые живут
          в кольце 2¹⁵⁰ и гасят долг только в точке наблюдения — так же, как otcc_py, без диспетчера меток.
        </p>
      </header>

      <div className="mt-4 flex flex-wrap gap-2">
        {SAMPLES.map((s) => (
          <button
            key={s.id}
            type="button"
            onClick={() => pick(s.id)}
            className={
              sample === s.id
                ? "rounded-md bg-accent px-3 py-2 font-mono text-xs text-bg"
                : "rounded-md border border-line bg-surface px-3 py-2 font-mono text-xs text-muted"
            }
          >
            {s.label}
          </button>
        ))}
      </div>

      <div className="mt-4 grid grid-cols-1 gap-3 lg:grid-cols-2">
        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <h2 className="font-mono text-xs tracking-wide text-muted">input.c</h2>
            <div className="flex gap-2">
              <Toggle on={trap} label="--trap" onClick={() => setTrap((v) => !v)} />
              <Toggle on={asan} label="asan" onClick={() => setAsan((v) => !v)} />
            </div>
          </div>
          <textarea
            value={source}
            onChange={(e) => setSource(e.target.value)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                e.preventDefault();
                void go(true);
              }
            }}
            spellCheck={false}
            className="pane w-full resize-none rounded-md border border-line bg-bg p-3 font-mono text-sm leading-relaxed text-fg outline-none focus:border-accent"
            aria-label="Исходник C"
          />
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void go(true)}
              className="inline-flex items-center gap-2 rounded-md bg-accent px-4 py-2 font-mono text-sm text-bg disabled:opacity-60"
            >
              <Play className="size-4" aria-hidden />
              {busy ? "считаю" : "запустить"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void go(false)}
              className="rounded-md border border-line bg-surface px-4 py-2 font-mono text-sm text-fg disabled:opacity-60"
            >
              только Python
            </button>
          </div>
        </section>

        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <h2 className="font-mono text-xs tracking-wide text-muted">python</h2>
            <p className="font-mono text-xs text-muted">
              {result?.functions?.length ? result.functions.join(" ") : "функции появятся после сборки"}
            </p>
          </div>
          <pre className="pane overflow-auto rounded-md border border-line bg-surface p-3 font-mono text-sm leading-relaxed text-fg">
            {result?.python || "Справа будет ast.unparse: плюс останется плюсом, не вызовом рантайма."}
          </pre>
        </section>
      </div>

      <section className="mt-4 rounded-md border border-line bg-surface">
        <div className="flex items-center justify-between border-b border-line px-3 py-2">
          <h2 className="font-mono text-xs tracking-wide text-muted">вывод</h2>
          <p className="font-mono text-xs text-fg">
            {compileError ? "ошибка" : ran ? `код ${result?.exitCode}` : "ещё не запускали"}
          </p>
        </div>
        <div className="grid grid-cols-1 gap-0 md:grid-cols-2">
          <pre className="min-h-24 overflow-auto whitespace-pre-wrap p-3 font-mono text-sm text-fg">
            {result?.stdout || (compileError ? "" : "stdout")}
          </pre>
          <pre className="min-h-24 overflow-auto whitespace-pre-wrap border-t border-line p-3 font-mono text-sm text-accent md:border-t-0 md:border-l">
            {compileError || result?.stderr || "stderr"}
          </pre>
        </div>
      </section>
    </main>
  );
}

function Toggle({ on, label, onClick }: { on: boolean; label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={on}
      className={
        on
          ? "rounded-md bg-fg px-2 py-1 font-mono text-xs text-bg"
          : "rounded-md border border-line px-2 py-1 font-mono text-xs text-muted"
      }
    >
      {label}
    </button>
  );
}

# cpyast

Компилятор C99 → Python AST и веб-стенд к нему.
Кодоген в духе otcc_py: знаковая арифметика — обычные операторы Python,
беззнаковая — кольцо 2^150 с маской в точках наблюдения.

## Компилятор (`compiler/`)

Зависимостей нет, хватает Python 3.10+.

```
python3 cpyast.py examples/hello.c
python3 cpyast.py --run examples/fib.c
python3 cpyast.py --run --trap examples/trap.c
python3 cpyast.py --run --no-asan examples/hello.c -o out.py
```

`--json` на stdin принимает объект `{source, run, trap, noAsan, mlong, stdinB64}`
и печатает JSON: `python`, `stdoutB64`, `exitCode`, `compileError`.
Этим пользуется стенд.

Флаги:

- `--run` — скомпилировать и выполнить
- `--trap` — ловить знаковое переполнение и сдвиг на промежуточных шагах
- `--no-asan` / `--asan` — проверки границ памяти (по умолчанию включены)
- `-mlong=32|64`

Семантика коротко: знаковые `+ - *` — нативный Python `int` (без обрезки,
если не `--trap`). Беззнаковые живут в кольце 2^150. Деление — к нулю, как в C.
Ошибки времени выполнения: `file.c:L: in func(): runtime error: …`.

## Стенд (`stand/`)

Веб-площадка: слева исходник C, справа сгенерированный Python, снизу stdout.
Примеры на чипах: Привет, Рекурсия, Кольцо 2^150, Память, Ловушка, Граница.
Тумблеры «ловушка» (`--trap`) и ASan.

Стенд — это UI поверх того же `python3 cpyast.py --json`:

- `stand/src/routes/index.tsx` — редактор, примеры, запуск
- `stand/src/lib/compile.server.ts` — вызов компилятора
- `stand/src/styles.css` — оформление (бумага / медь / IBM Plex Mono + Newsreader)
- `stand/screenshots/` — как стенд выглядит

Сам по себе каталог `stand/` не поднимается: он встроен в приложение
TanStack Start. Чтобы гонять локально, нужен тот каркас и `npm install`,
а `compile.server.ts` ищет компилятор как `python3 cpyast.py` из корня проекта
(в стенде путь зашит как `/workspace/cpyast.py` — поправьте на свой).

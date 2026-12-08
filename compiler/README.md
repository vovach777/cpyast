# cpyast — компилятор

```
python3 cpyast.py examples/hello.c          # только Python
python3 cpyast.py --run examples/fib.c      # выполнить
python3 cpyast.py --run --trap examples/trap.c
```

Пакет: `cpyast/compile.py` (кодоген), `cpyast/rt.py` (рантайм и память),
`cpyast/cli.py` (CLI и `--json`), `cpyast/preprocess.py`, `cpyast/headers.py`.
Точка входа: `cpyast.py` или `python -m cpyast`.

# cpyast

Зависимость: `pycparser` (`pip install pycparser`). Дальше хватает CPython 3.10+.

```
python3 cpyast.py examples/b1_ptr.c
python3 cpyast.py --run examples/b1_ptr.c
python3 cpyast.py --run --trap examples/trap.c
python3 cpyast.py examples/b1_ptr.c -o out.py && python3 out.py
```

`-o out.py` кладёт бутстрап: `_rt` берётся из `sys.modules['cpyast_rt']`, иначе `from cpyast.rt import install`. Запускать `out.py` надо так, чтобы пакет `cpyast` был в `sys.path` (скрипт лежит рядом с каталогом `cpyast/`, либо задан `PYTHONPATH`).

`--no-asan` выключает и проверки в сгенерированном коде, и `RT.asan` (отчёт об утечках).

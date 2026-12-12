# cpyast

Зависимость: `pycparser` (`pip install pycparser`). Дальше хватает CPython 3.10+.

```
python3 cpyast.py examples/b1_ptr.c
python3 cpyast.py --run examples/b1_ptr.c
python3 cpyast.py --run --trap examples/trap.c
python3 cpyast.py examples/b1_ptr.c -o out.py && python3 out.py
```

По умолчанию (`-o out.py`, `stdout`, `--run`) генерируется самодостаточная амальгама со встроенным `cpyast.rt` (не требует `PYTHONPATH`). Для вывода с внешним импортом `from cpyast.rt import install` используйте `--use-rt`.

`--no-asan` выключает и проверки в сгенерированном коде, и `RT.asan` (отчёт об утечках).

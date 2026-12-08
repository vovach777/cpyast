# cpyast regression suite v2 (обязательный)

    python3 tests/run.py            # из каталога compiler/, ищет ../cpyast.py
    python3 tests/run.py path/to/cpyast.py -k m3_

58 случаев, 67 прогонов (palic89 ещё и через `-o`). Эталон stdout — gcc x86-64; для диагностик — подстрока stderr и ненулевой код.
Случаи `m3_*` — задача M3 (без goto). Собран `research/claude/cpyast_probe/make_suite.py` в vovach777/otcc_py.
Правила: случаи и `.out` не править и не удалять — только добавлять. Не согласен с эталоном — пиши в ответе.

# cpyast regression suite (обязательный)

    python3 tests/run.py            # из каталога compiler/, ищет ../cpyast.py
    python3 tests/run.py path/to/cpyast.py -k palic

43 случая, 52 прогона (palic89 ещё и через `-o`). Эталон stdout — gcc; для диагностик — подстрока stderr и ненулевой код.
Собран `research/claude/cpyast_probe/make_suite.py` в vovach777/otcc_py.
Правила: случаи и `.out` не править и не удалять — только добавлять. Не согласен с эталоном — пиши в ответе.

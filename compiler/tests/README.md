# cpyast regression suite v9 (обязательный)

    python3 tests/run.py            # из каталога compiler/, ищет ../cpyast.py

108 случаев, 118 прогонов. Эталон stdout — gcc x86-64 (-O0, -lm); для диагностик — подстрока stderr и ненулевой код;
`[-o]` — самостоятельный .py; `[codegen]` — форма сгенерированного кода (счётчики подстрок).
v9: `float_h_flib` заменён на `float_h_flib_rt` (аргументы volatile — эталон из runtime glibc, а не из свёртки констант gcc).
Первая строка вывода — версии python и pycparser. Набор обязан проходить на pycparser 2.21, 3.11 и 3.12 (NumPy 2).
Собран `research/claude/cpyast_probe/make_suite.py` в vovach777/otcc_py.
Правила: случаи и `.out` не править и не удалять — только добавлять. Не согласен с эталоном — пиши в ответе.

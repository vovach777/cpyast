# cpyast regression suite v10 (обязательный)

    python3 tests/run.py            # из каталога compiler/, ищет ../cpyast.py
    python3 tests/run.py path/to/cpyast.py -k pp_

113 случаев, 123 прогона. Эталон stdout — gcc x86-64 (-O0, -lm); для диагностик — подстрока stderr и ненулевой код;
`[-o]` — самостоятельный .py; `[codegen]` — форма сгенерированного кода (счётчики подстрок).
v10: + 5 случаев препроцессора `pp_*` (`c/pp_local.h` — заголовок для `#include "..."` относительно исходника).
Первая строка вывода — версии python и pycparser. Набор обязан проходить на pycparser 2.21, 3.11 и 3.12 (NumPy 2).
Собран `research/claude/cpyast_probe/make_suite.py` в vovach777/otcc_py.
Правила: случаи и `.out` не править и не удалять — только добавлять. Не согласен с эталоном — пиши в ответе.

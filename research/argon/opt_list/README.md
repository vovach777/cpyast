# `opt_list` + `opt_views` — оптимизационные проходы для `--no-asan` и полигон `palic89`

Постпроцессоры для вывода `cpyast --no-asan` (триплет `any-cpython-any-f64`, плоская куча на `bytearray` с общим реестром из 42 типизированных `memoryview` без предположений о выравнивании) и воспроизводимый полигон проверки корректности и производительности.

## Состав каталога

- `opt_list.py` — агрессивный инлайнинг внутренних нерекурсивных функций с одним выходом (с удалением мёртвых копий) + общемодульная статическая промоция однородных неэскейпящих локальных и глобальных буферов до `MAX_LIST_ELEMS = 262144` в нативный Python `list`.
- `opt_views.py` — вынос типизированных `memoryview` из общего реестра `_rt.view_ops()` в преамбулу циклов (`_vb = base >> sh`, `_vr = _Vi[base & (sz - 1)]`, запись через беззнаковый view с маской `_VI[k][b] = v & 0xFFFFFFFF`) + перезагрузка локальных view после вызовов, которые могут выделять память по графу вызовов. На big-endian (`sys.byteorder != 'little'`) оставляет `struct`.
- `palic89_file.c` — файловый CLI-вариант `palic89` (`palic89 <in_file> <out_file>`, без ключей, автоопределение `P6` / `P89` по сигнатуре, ошибка `rc=1` без создания выходного файла на битой сигнатуре).
- `test_unaligned.c` — проверка невыровненных `int*` (+1/+2/+3), `short*` (+1) и `double*` (+3/+5) на чтение и запись в циклах против `gcc`.
- `test_grow_in_loop.c` — проверка роста `bytearray`-кучи (`malloc` внутри тела цикла) при вынесенном view против `gcc` (без `BufferError` и без `ValueError`).
- `run_polygon.sh` — воспроизводимый прогон с нуля во временном каталоге (`mktemp -d`, очищается при выходе; рабочий каталог репозитория остаётся чистым).

## Запуск

```bash
# Полигон: test_unaligned, test_grow_in_loop, palic89 round-trip, негативный тест и бенчмарк
bash research/argon/opt_list/run_polygon.sh

# Прогон opt_list, opt_views и связки opt_list+opt_views по всей базе compiler/tests/cases.json
bash research/argon/opt_list/run_polygon.sh --corpus

# Оба режима подряд
bash research/argon/opt_list/run_polygon.sh --all
```

## Результаты прогона (база `7e46e95` + реестр view, Python 3.11.2, 1 поток)

### 1. Целевые тесты

- `test_unaligned.c` (`opt_views`: 13 вынесенных view, 0 перезагрузок): `sum_i=3220626978 sum_s=-310 sum_d=110.000000` — совпадение с `gcc -O2` под `opt_views` и `--asan`.
- `test_grow_in_loop.c` (`opt_views`: 6 вынесенных view, 6 перезагрузок): `acc=13536` — совпадение с `gcc -O2` под `opt_views` и `--asan`, без `BufferError` и без `ValueError`.

### 2. Полигон `palic89_file.c`

Побайтовый round-trip (`orig.ppm → out.p89 → dec.ppm`, `out.p89 == gcc.p89`) пройден на всех 3 картинках (`extreme_80x80.ppm`, `noise_63x65.ppm`, `grad_1x37.ppm`) для всех вариантов; негативный тест (`BAD!`) даёт `rc=1` и не создаёт выходной файл.

Замер in-process `_rt.run_main` (1 прогрев + 5 прогонов, `min / median` в мс; `gcc -O2` — subprocess):

| Изображение | Вариант | Encode min / med (мс) | Decode min / med (мс) | Ускорение к flat `--no-asan` (med) |
| :--- | :--- | :---: | :---: | :---: |
| `extreme_80x80.ppm` | `gcc -O2` (subproc) | 1.35 / 1.43 | 1.05 / 1.08 | — |
| `extreme_80x80.ppm` | `--asan` (до per-block views, `7e46e95`) | 205.26 / 211.65 | 159.41 / 161.48 | — |
| `extreme_80x80.ppm` | `--asan` (после per-block views) | 179.07 / 186.41 | 137.91 / 138.32 | 1.14× / 1.17× к `--asan` до |
| `extreme_80x80.ppm` | flat ABI `--no-asan` | 109.61 / 115.18 | 87.76 / 92.20 | 1.00× / 1.00× |
| `extreme_80x80.ppm` | `+ view` (`opt_views`) | 103.09 / 108.19 | 76.60 / 78.99 | 1.06× / 1.17× |
| `extreme_80x80.ppm` | `+ opt_list` | 82.98 / 84.17 | 62.56 / 65.04 | 1.37× / 1.42× |
| `extreme_80x80.ppm` | **`+ opt_list + view`** | **79.09 / 82.10** | **63.88 / 65.12** | **1.40× / 1.42×** |
| `noise_63x65.ppm` | `gcc -O2` (subproc) | 1.19 / 1.22 | 0.98 / 1.01 | — |
| `noise_63x65.ppm` | `--asan` (до per-block views, `7e46e95`) | 120.53 / 123.05 | 93.00 / 95.79 | — |
| `noise_63x65.ppm` | `--asan` (после per-block views) | 104.50 / 108.13 | 82.69 / 85.55 | 1.14× / 1.12× к `--asan` до |
| `noise_63x65.ppm` | flat ABI `--no-asan` | 67.12 / 69.23 | 54.02 / 57.31 | 1.00× / 1.00× |
| `noise_63x65.ppm` | `+ view` (`opt_views`) | 63.00 / 65.16 | 48.36 / 49.20 | 1.06× / 1.16× |
| `noise_63x65.ppm` | `+ opt_list` | 47.02 / 48.73 | 38.84 / 41.25 | 1.42× / 1.39× |
| `noise_63x65.ppm` | **`+ opt_list + view`** | **48.14 / 48.75** | **38.76 / 40.55** | **1.42× / 1.41×** |

### 3. База тестов `compiler/tests/cases.json` (`--corpus`)

Всего записей: **128** (`3` compile-error skip: `unknown_function`, `goto_undef_label`, `uring_int128`; `17` ASan-only негативных skip; **108** проверяемых в `--no-asan`):
- `opt_list`: **108 / 108 PASS** (`37` opt, `71` no-op, **0 FAIL**)
- `opt_views`: **108 / 108 PASS** (`29` opt, `79` no-op, **0 FAIL**)
- `opt_list + opt_views`: **108 / 108 PASS** (`42` opt, `66` no-op, **0 FAIL**)

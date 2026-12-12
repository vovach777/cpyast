"""Замеры прототипа RFC (pages.py) против плоской кучи flat ABI.

    python3 bench.py

1. горячий цикл по int*: плоская куча + struct / страницы, холодный доступ /
   страницы, view вынесен в преамбулу;
2. цена преамбулы: функция с коротким циклом, вызванная много раз;
3. холодный одиночный доступ: плоская куча против страниц;
4. блокировка: функция держит view и делает malloc -- resize запрещён,
   открывается новая страница; данные целы, после выхода resize снова можно.
"""
import mmap
import struct
import timeit

from pages import Heap, PAGE_SHIFT

_I32 = struct.Struct('<i')
_ui, _pi = _I32.unpack_from, _I32.pack_into

N = 20000
H = mmap.mmap(-1, 1 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)  # flat ABI
heap = Heap()
pa = heap.malloc(4 * N)
fa = 64


# --- 1. горячий цикл: s += a[i]; a[i] = s & 0x7fffffff -------------------
def flat_struct(a, n):
    s = 0
    for i in range(n):
        s += _ui(H, a + 4 * i)[0]
        _pi(H, a + 4 * i, s & 0x7fffffff)
    return s


def paged_cold(a, n):
    s = 0
    rd, wr = heap.rd_i32, heap.wr_i32
    for i in range(n):
        s += rd(a + 4 * i)
        wr(a + 4 * i, s & 0x7fffffff)
    return s


def paged_cold_inline(a, n):
    # холодный доступ без вызова метода: страница по старшим битам на каждом
    # доступе -- так выглядел бы сгенерированный код без выноса
    s = 0
    P = heap.pages
    for i in range(n):
        q = a + 4 * i
        s += _ui(P[q >> PAGE_SHIFT].mm, q & 0xffffffffff)[0]
        _pi(P[q >> PAGE_SHIFT].mm, q & 0xffffffffff, s & 0x7fffffff)
    return s


def paged_hoisted(a, n):
    r = heap.view_i32(a)                 # преамбула: страница, view, индекс
    if r is None:
        return paged_cold(a, n)          # не выровнен -- медленный путь
    v, b = r
    s = 0
    for i in range(n):
        s += v[b + i]
        v[b + i] = s & 0x7fffffff
    return s


def per_elem(fn, a, n=N, number=20):
    return min(timeit.repeat(lambda: fn(a, n), number=number, repeat=5)) / number / n * 1e9


print('1. горячий цикл, нс на элемент (чтение + запись + сложение)')
ref = flat_struct(fa, N)
for name, fn, a in [('плоская куча, struct', flat_struct, fa),
                    ('страницы, холодный (метод)', paged_cold, pa),
                    ('страницы, холодный (инлайн)', paged_cold_inline, pa),
                    ('страницы, view в преамбуле', paged_hoisted, pa)]:
    H[fa:fa + 4 * N] = bytes(4 * N)
    heap.pages[0].mm[pa:pa + 4 * N] = bytes(4 * N)
    assert fn(a, N) == ref, name
    print('   %-30s %6.1f' % (name, per_elem(fn, a)))

# --- 2. цена преамбулы ------------------------------------------------------
print('2. короткий цикл (n=4), мкс на вызов функции')
for name, fn, a in [('плоская куча, struct', flat_struct, fa),
                    ('страницы, view в преамбуле', paged_hoisted, pa)]:
    t = min(timeit.repeat(lambda: fn(a, 4), number=20000, repeat=5)) / 20000 * 1e6
    print('   %-30s %6.2f' % (name, t))
print('   cast-view отдельно: %.2f мкс' % (
    min(timeit.repeat(lambda: memoryview(heap.pages[0].mm).cast('i'), number=20000, repeat=5)) / 20000 * 1e6))

# --- 3. холодный одиночный доступ ----------------------------------------
print('3. одиночное чтение вне цикла, нс')
t_flat = min(timeit.repeat(lambda: _ui(H, fa)[0], number=200000, repeat=5)) / 200000 * 1e9
P = heap.pages
t_pg = min(timeit.repeat(lambda: _ui(P[pa >> PAGE_SHIFT].mm, pa & 0xffffffffff)[0], number=200000, repeat=5)) / 200000 * 1e9
print('   плоская куча %.1f, страницы %.1f (+%.0f%%)' % (t_flat, t_pg, (t_pg / t_flat - 1) * 100))

# --- 4. блокировка и запасная страница -------------------------------------
print('4. malloc при открытом view')
h = Heap(base=1 << 20)                   # маленькая страница, чтобы быстро упереться
p = h.malloc(4 * 1000)
v, b = h.view_i32(p)
for i in range(1000):
    v[b + i] = i
got = [h.malloc(64 << 10) for _ in range(40)]   # 2.5 МиБ при странице 1 МиБ
print('   при открытом view:', h.stats, 'страниц', len(h.pages))
assert all(v[b + i] == i for i in range(1000))
assert len({q >> PAGE_SHIFT for q in got}) > 1
del v
h.malloc(4 << 20)
print('   после выхода (view отпущен):', h.stats, 'страниц', len(h.pages))
assert h.stats['resize'] >= 1
for q in got:
    h.free(q)
q = h.malloc(64 << 10)
print('   free + malloc того же размера: reuse =', h.stats['reuse'], 'страница', q >> PAGE_SHIFT)
print('OK')

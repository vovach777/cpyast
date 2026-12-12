"""Прототип RFC «вынос типизированных view в преамбулу + расширяемые страницы кучи».

Куча -- до 256 страниц, каждая -- bytearray (или анонимный mmap при USE_MMAP).
Адрес = (номер страницы << PAGE_SHIFT) | смещение. NULL = 0: смещение 0
страницы 0 не выдаётся. Объект всегда целиком внутри одной страницы.

malloc: 1) свободный блок того же размера (страница с наибольшим свободным
местом); 2) бамп в последней странице; 3) resize последней страницы на месте;
4) если resize запрещён открытым view (BufferError) или не удался -- новая
страница max(32 МиБ, запрос); 5) 256 страниц -- MemoryError (OOM).

Доступ:
* холодный (не вынесенный) -- rd_i32/wr_i32: страница по старшим битам +
  struct по смещению;
* вынесенный в преамбулу -- view_i32(p) -> (memoryview страницы, индекс
  элемента); пока view жив, страница заблокирована для resize.
"""
import mmap
import struct

PAGE_SHIFT = 40
OFF_MASK = (1 << PAGE_SHIFT) - 1
PAGE_BASE = 32 << 20
MAX_PAGES = 256

_I32 = struct.Struct('<i')
_ui, _pi = _I32.unpack_from, _I32.pack_into


USE_MMAP = False    # песочницы эмулируют mmap -- по умолчанию bytearray


def _new_mm(n):
    if USE_MMAP:
        return mmap.mmap(-1, n, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    return bytearray(n)


def _grow(mm, n):
    """Рост страницы на месте; BufferError, если на ней открыт view."""
    if isinstance(mm, bytearray):
        mm.extend(bytes(n - len(mm)))   # bytes(): без второй копии
    else:
        mm.resize(n)


class Page:
    __slots__ = ('id', 'mm', 'top', 'bins', 'freeb')

    def __init__(self, pid, size):
        self.id = pid
        self.mm = _new_mm(size)
        self.top = 16 if pid == 0 else 0     # NULL: смещение 0 страницы 0 не выдаём
        self.bins = {}                       # размер -> [смещения] после free
        self.freeb = 0                       # байт в bins


class Heap:
    def __init__(self, base=PAGE_BASE, max_pages=MAX_PAGES):
        self.base = base
        self.max_pages = max_pages
        self.pages = [Page(0, base)]
        self.sizes = {}                      # адрес -> размер блока
        self.stats = {'resize': 0, 'resize_blocked': 0, 'new_page': 0, 'reuse': 0}

    # -- выделение ---------------------------------------------------------
    def malloc(self, n):
        sz = (n + 15) & ~15 or 16
        # 1. повторное использование: страница с наибольшим свободным местом
        best = None
        for pg in self.pages:
            if pg.bins.get(sz) and (best is None or pg.freeb > best.freeb):
                best = pg
        if best is not None:
            off = best.bins[sz].pop()
            best.freeb -= sz
            self.stats['reuse'] += 1
            return self._give(best, off, sz)
        pg = self.pages[-1]
        # 2. бамп в последней странице
        if pg.top + sz <= len(pg.mm):
            off = pg.top
            pg.top += sz
            return self._give(pg, off, sz)
        # 3. resize на месте (виртуально вдвое, страницы ленивые)
        want = max(pg.top + sz, 2 * len(pg.mm))
        if want <= OFF_MASK:
            try:
                _grow(pg.mm, want)
                self.stats['resize'] += 1
                off = pg.top
                pg.top += sz
                return self._give(pg, off, sz)
            except BufferError:              # страницу держит открытый view
                self.stats['resize_blocked'] += 1
            except (OSError, ValueError, SystemError):
                pass
        # 4. новая страница
        if len(self.pages) >= self.max_pages:
            raise MemoryError('out of memory: %d pages' % self.max_pages)
        pg = Page(len(self.pages), max(self.base, (sz + 4095) & ~4095))
        self.pages.append(pg)
        self.stats['new_page'] += 1
        off = pg.top
        pg.top += sz
        return self._give(pg, off, sz)

    def _give(self, pg, off, sz):
        p = (pg.id << PAGE_SHIFT) | off
        self.sizes[p] = sz
        return p

    def free(self, p):
        sz = self.sizes.pop(p, 0)
        if sz:
            pg = self.pages[p >> PAGE_SHIFT]
            pg.bins.setdefault(sz, []).append(p & OFF_MASK)
            pg.freeb += sz

    # -- холодный доступ ---------------------------------------------------
    def rd_i32(self, p):
        return _ui(self.pages[p >> PAGE_SHIFT].mm, p & OFF_MASK)[0]

    def wr_i32(self, p, v):
        _pi(self.pages[p >> PAGE_SHIFT].mm, p & OFF_MASK, v)

    # -- вынос в преамбулу ---------------------------------------------------
    def view_i32(self, p):
        """(view страницы как int32, индекс элемента) или None, если адрес не
        выровнен -- тогда вызывающий идёт медленным путём."""
        off = p & OFF_MASK
        if off & 3:
            return None
        return memoryview(self.pages[p >> PAGE_SHIFT].mm).cast('i'), off >> 2

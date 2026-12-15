"""Memory-model-independent C library pieces beyond stdio, passed through to Python.

Shared source for cpyast, otcc_py and pcc, like libpy/stdio.py. A compiler gives an adapter:
  read_cstr(p) -> bytes         NUL-terminated string at p (without the NUL)
  read_bytes(p, n) -> bytes     n raw bytes at p
  write_bytes(p, data) -> None  raw bytes to p
  alloc_static(n) -> int        a block that lives forever (static buffers of localtime etc.)
  malloc(n) -> int              heap block (strndup)
  exit_noflush(code)            leave the program without flushing stdio (_exit)
and its Stdio instance. Pointers are whatever the compiler uses (ints with p + k arithmetic).

Where the result is visible from outside, the behaviour follows glibc on x86-64 (LP64):
write() bypasses the stdio buffer, _exit() loses it, struct tm / timeval / timespec have the
glibc layout, scanf has the glibc return values (EOF only on input failure before the first
conversion).
"""

import os
import re
import struct
from functools import cmp_to_key


class LongJmp(Exception):
    """Non-local jump raised by longjmp(buf, val) and caught by setjmp dispatchers."""

    __slots__ = ("buf", "val")

    def __init__(self, buf: int, val: int = 1):
        self.buf = int(buf)
        self.val = int(val) or 1
        super().__init__(f"longjmp({self.buf}, {self.val})")


_FLT_RE = re.compile(
    rb"\s*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|"
    rb"0[xX](?:[0-9a-fA-F]+\.?[0-9a-fA-F]*|\.[0-9a-fA-F]+)(?:[pP][+-]?\d+)?|"
    rb"inf(?:inity)?|nan(?:\([^)]*\))?))",
    re.I,
)
import sys
import time as _time

CLOCKS_PER_SEC = 1000000

# struct tm (glibc, LP64): 9 int, pad, long tm_gmtoff, const char *tm_zone -- 56 bytes
_TM = struct.Struct("<9i4xqQ")
TM_SIZE = _TM.size

_WS = b" \t\n\v\f\r"


class Libc:
    def __init__(self, stdio, read_cstr, read_bytes, write_bytes, alloc_static, malloc,
                 exit_noflush, *, mlong=64, set_errno=None):
        self.stdio = stdio
        self._rc = read_cstr
        self._rb = read_bytes
        self._wb = write_bytes
        self._alloc_static = alloc_static
        self._malloc = malloc
        self._exit_noflush = exit_noflush
        self.mlong = 32 if mlong == 32 else 64
        self._set_errno = set_errno if set_errno is not None else (lambda e: None)
        self._tm_buf = 0
        self._asc_buf = 0
        self._zones = {}
        self._tok = 0
        self._errno_ptr = 0
        self._env_cache = {}

    # --- small helpers -----------------------------------------------------------------

    def _err(self, exc):
        self._set_errno(getattr(exc, "errno", None) or 5)
        return -1

    def _wint(self, p, val, size, signed):
        fmt = {1: "b", 2: "h", 4: "i", 8: "q"}[size]
        if not signed:
            fmt = fmt.upper()
        bits = size * 8
        val = int(val) & ((1 << bits) - 1)
        if signed and val >> (bits - 1):
            val -= 1 << bits
        self._wb(p, struct.pack("<" + fmt, val))

    def _rint(self, p, size, signed):
        fmt = {1: "b", 2: "h", 4: "i", 8: "q"}[size]
        return struct.unpack("<" + (fmt if signed else fmt.upper()), self._rb(p, size))[0]

    # --- scanf family ------------------------------------------------------------------

    def _vscan(self, getc, ungetc, fmt, ptrs):
        """Core of scanf/fscanf: getc() -> int (-1 at EOF), ungetc(c). Returns the number of
        assignments, or -1 on input failure before the first conversion."""
        f = fmt
        nf = len(f)
        fi = 0
        ai = 0
        assigned = 0
        consumed = 0
        convs = 0
        peek = [None]

        def get():
            nonlocal consumed
            if peek[0] is not None:
                c = peek[0]
                peek[0] = None
            else:
                c = getc()
            if c >= 0:
                consumed += 1
            return c

        def unget(c):
            nonlocal consumed
            if c >= 0:
                peek[0] = c
                consumed -= 1

        def skip_ws():
            c = get()
            while c >= 0 and c in _WS:
                c = get()
            unget(c)
            return c

        def done(failed_input):
            if peek[0] is not None:
                ungetc(peek[0])
            if failed_input and convs == 0:
                return -1
            return assigned

        while fi < nf:
            ch = f[fi]
            if ch in _WS:
                while fi < nf and f[fi] in _WS:
                    fi += 1
                skip_ws()
                continue
            if ch != 37:  # literal
                c = get()
                if c < 0:
                    return done(True)
                if c != ch:
                    unget(c)
                    return done(False)
                fi += 1
                continue
            fi += 1
            if fi < nf and f[fi] == 37:
                c = skip_ws()
                c = get()
                if c != 37:
                    unget(c)
                    return done(c < 0)
                fi += 1
                continue
            suppress = False
            if fi < nf and f[fi] == 42:
                suppress = True
                fi += 1
            width = 0
            while fi < nf and 48 <= f[fi] <= 57:
                width = width * 10 + f[fi] - 48
                fi += 1
            length = b""
            if f[fi:fi + 2] in (b"hh", b"ll"):
                length = f[fi:fi + 2]
                fi += 2
            elif fi < nf and f[fi] in b"hlLjzt":
                length = f[fi:fi + 1]
                fi += 1
            if fi >= nf:
                return done(False)
            conv = f[fi]
            fi += 1

            def dst():
                nonlocal ai
                p = ptrs[ai] if ai < len(ptrs) else 0
                ai += 1
                return p

            if conv == 110:  # %n
                if not suppress:
                    self._store_int(dst(), consumed, length, True)
                continue
            if conv in b"diouxXp":
                c = skip_ws()
                if c < 0:
                    return done(True)
                lim = width or 1 << 30
                s = bytearray()
                c = get()
                if c in (43, 45) and len(s) < lim:
                    s.append(c)
                    c = get()
                base = {100: 10, 117: 10, 111: 8, 120: 16, 88: 16, 112: 16, 105: 0}[conv]
                if base in (0, 16) and c == 48 and len(s) < lim:
                    s.append(c)
                    c = get()
                    if c in (120, 88) and len(s) < lim:
                        s.append(c)
                        c = get()
                        base = 16
                    elif base == 0:
                        base = 8
                if base == 0:
                    base = 10
                digs = b"01234567" if base == 8 else (b"0123456789abcdefABCDEF" if base == 16 else b"0123456789")
                while c >= 0 and c in digs and len(s) < lim:
                    s.append(c)
                    c = get()
                unget(c)
                body = bytes(s).lstrip(b"+-")
                if body[:2].lower() == b"0x":
                    body = body[2:]
                if not body and not bytes(s).lstrip(b"+-").startswith(b"0"):
                    return done(False)  # matching failure
                v = int(body or b"0", base)
                if s[:1] == b"-":
                    v = -v
                convs += 1
                if not suppress:
                    if conv == 112:
                        self._wint(dst(), v, 8, False)
                    else:
                        self._store_int(dst(), v, length, conv in b"di")
                    assigned += 1
                continue
            if conv in b"eEfFgGaA":
                c = skip_ws()
                if c < 0:
                    return done(True)
                lim = width or 1 << 30
                s = bytearray()
                c = get()
                if c in (43, 45):
                    s.append(c)
                    c = get()
                word = bytearray()
                while c >= 0 and (65 <= c <= 90 or 97 <= c <= 122) and len(word) < 8 and not (48 <= c <= 57):
                    if not word and c in b"eE":
                        break
                    word.append(c)
                    c = get()
                lw = bytes(word).lower()
                if lw:
                    if lw.startswith(b"inf") or lw.startswith(b"nan"):
                        unget(c)
                        v = float(bytes(s) + lw[:3])
                    else:
                        unget(c)
                        return done(False)
                else:
                    seen = False
                    while c >= 0 and 48 <= c <= 57 and len(s) < lim:
                        s.append(c)
                        c = get()
                        seen = True
                    if c == 46 and len(s) < lim:
                        s.append(c)
                        c = get()
                        while c >= 0 and 48 <= c <= 57 and len(s) < lim:
                            s.append(c)
                            c = get()
                            seen = True
                    if seen and c in (101, 69) and len(s) < lim:
                        s.append(c)
                        c = get()
                        if c in (43, 45):
                            s.append(c)
                            c = get()
                        while c >= 0 and 48 <= c <= 57 and len(s) < lim:
                            s.append(c)
                            c = get()
                    unget(c)
                    if not seen:
                        return done(False)
                    t = bytes(s)
                    if t[-1:] in (b"e", b"E", b"+", b"-") and len(t) > 1:
                        t = t.rstrip(b"+-").rstrip(b"eE")
                    v = float(t)
                convs += 1
                if not suppress:
                    p = dst()
                    if length in (b"l", b"L"):
                        self._wb(p, struct.pack("<d", v))
                    else:
                        self._wb(p, struct.pack("<f", v))
                    assigned += 1
                continue
            if conv == 115:  # %s
                c = skip_ws()
                if c < 0:
                    return done(True)
                lim = width or 1 << 30
                s = bytearray()
                c = get()
                while c >= 0 and c not in _WS and len(s) < lim:
                    s.append(c)
                    c = get()
                unget(c)
                convs += 1
                if not suppress:
                    self._wb(dst(), bytes(s) + b"\0")
                    assigned += 1
                continue
            if conv == 99:  # %c
                n = width or 1
                s = bytearray()
                while len(s) < n:
                    c = get()
                    if c < 0:
                        break
                    s.append(c)
                if not s:
                    return done(True)
                convs += 1
                if not suppress:
                    self._wb(dst(), bytes(s))
                    assigned += 1
                continue
            if conv == 91:  # %[set]
                neg = False
                if fi < nf and f[fi] == 94:
                    neg = True
                    fi += 1
                members = set()
                first = True
                while fi < nf and (first or f[fi] != 93):
                    a = f[fi]
                    if fi + 2 < nf and f[fi + 1] == 45 and f[fi + 2] != 93:
                        members.update(range(a, f[fi + 2] + 1))
                        fi += 3
                    else:
                        members.add(a)
                        fi += 1
                    first = False
                fi += 1  # ]
                lim = width or 1 << 30
                s = bytearray()
                c = get()
                while c >= 0 and ((c in members) != neg) and len(s) < lim:
                    s.append(c)
                    c = get()
                unget(c)
                if not s:
                    return done(c < 0)
                convs += 1
                if not suppress:
                    self._wb(dst(), bytes(s) + b"\0")
                    assigned += 1
                continue
            return done(False)  # unknown conversion
        return done(False)

    def _store_int(self, p, v, length, signed):
        if length == b"hh":
            size = 1
        elif length == b"h":
            size = 2
        elif length in (b"l", b"z", b"t", b"j"):
            size = 8 if (self.mlong == 64 or length in (b"j", b"z", b"t")) else 4
        elif length in (b"ll", b"L"):
            size = 8
        else:
            size = 4
        self._wint(p, v, size, signed)

    def _fmt_bytes(self, fmt):
        if isinstance(fmt, (bytes, bytearray)):
            return bytes(fmt)
        if isinstance(fmt, str):
            return fmt.encode("latin1")
        return self._rc(fmt)

    def fscanf(self, f, fmt, *ptrs):
        st = self.stdio
        return self._vscan(lambda: st.fgetc(f), lambda c: st.ungetc(c, f), self._fmt_bytes(fmt), ptrs)

    def scanf(self, fmt, *ptrs):
        return self.fscanf(1, fmt, *ptrs)

    def sscanf(self, src, fmt, *ptrs):
        data = self._rc(src)
        pos = [0]

        def getc():
            i = pos[0]
            if i >= len(data):
                return -1
            pos[0] = i + 1
            return data[i]

        def ungetc(c):
            pos[0] -= 1

        return self._vscan(getc, ungetc, self._fmt_bytes(fmt), ptrs)

    def gets(self, s):
        st = self.stdio
        out = bytearray()
        c = st.fgetc(1)
        if c < 0:
            return 0
        while c >= 0 and c != 10:
            out.append(c)
            c = st.fgetc(1)
        self._wb(s, bytes(out) + b"\0")
        return s

    # --- time.h --------------------------------------------------------------------------

    def time(self, tloc=0):
        t = int(_time.time())
        if tloc:
            self._wint(tloc, t, 8, True)
        return t

    def clock(self):
        return int(_time.process_time() * CLOCKS_PER_SEC)

    def difftime(self, a, b):
        return float(int(a) - int(b))

    def _zone(self, name):
        p = self._zones.get(name)
        if p is None:
            b = name.encode("latin1", "replace") + b"\0"
            p = self._alloc_static(len(b))
            self._wb(p, b)
            self._zones[name] = p
        return p

    def _put_tm(self, p, st):
        wday = (st.tm_wday + 1) % 7  # Python: Monday = 0, C: Sunday = 0
        self._wb(p, _TM.pack(st.tm_sec, st.tm_min, st.tm_hour, st.tm_mday, st.tm_mon - 1,
                             st.tm_year - 1900, wday, st.tm_yday - 1, max(st.tm_isdst, 0),
                             int(getattr(st, "tm_gmtoff", 0) or 0), self._zone(getattr(st, "tm_zone", "") or "")))
        return p

    def _get_tm(self, p):
        v = _TM.unpack(self._rb(p, TM_SIZE))
        return v

    def _tm_static(self):
        if not self._tm_buf:
            self._tm_buf = self._alloc_static(TM_SIZE)
        return self._tm_buf

    def localtime(self, timep):
        return self._put_tm(self._tm_static(), _time.localtime(self._rint(timep, 8, True)))

    def gmtime(self, timep):
        return self._put_tm(self._tm_static(), _time.gmtime(self._rint(timep, 8, True)))

    def localtime_r(self, timep, res):
        return self._put_tm(res, _time.localtime(self._rint(timep, 8, True)))

    def gmtime_r(self, timep, res):
        return self._put_tm(res, _time.gmtime(self._rint(timep, 8, True)))

    def mktime(self, tmp):
        sec, mn, hr, mday, mon, year, _w, _y, isdst, _g, _z = self._get_tm(tmp)
        try:
            t = int(_time.mktime((year + 1900, mon + 1, mday, hr, mn, sec, 0, 0, isdst if isdst >= 0 else -1)))
        except (OverflowError, ValueError):
            return -1
        self._put_tm(tmp, _time.localtime(t))  # mktime normalises the fields
        return t

    def _struct_time(self, tmp):
        sec, mn, hr, mday, mon, year, wday, yday, isdst, _g, _z = self._get_tm(tmp)
        return _time.struct_time((year + 1900, mon + 1, mday, hr, mn, sec, (wday - 1) % 7, yday + 1, isdst))

    def asctime(self, tmp):
        sec, mn, hr, mday, mon, year, wday, _y, _d, _g, _z = self._get_tm(tmp)
        days = "SunMonTueWedThuFriSat"
        months = "JanFebMarAprMayJunJulAugSepOctNovDec"
        s = "%.3s %.3s%3d %.2d:%.2d:%.2d %d\n" % (days[3 * (wday % 7):], months[3 * (mon % 12):],
                                                   mday, hr, mn, sec, year + 1900)
        if not self._asc_buf:
            self._asc_buf = self._alloc_static(64)
        self._wb(self._asc_buf, s.encode("latin1") + b"\0")
        return self._asc_buf

    def ctime(self, timep):
        return self.asctime(self.localtime(timep))

    def strftime(self, s, maxsize, fmt, tmp):
        try:
            out = _time.strftime(self._rc(fmt).decode("latin1"), self._struct_time(tmp)).encode("latin1", "replace")
        except ValueError:
            return 0
        if len(out) + 1 > int(maxsize):
            return 0
        self._wb(s, out + b"\0")
        return len(out)

    def gettimeofday(self, tv, tz=0):
        t = _time.time()
        if tv:
            sec = int(t)
            self._wb(tv, struct.pack("<qq", sec, int((t - sec) * 1000000)))
        return 0

    def clock_gettime(self, clk, tp):
        t = _time.monotonic() if int(clk) == 1 else _time.time()
        sec = int(t)
        self._wb(tp, struct.pack("<qq", sec, int((t - sec) * 1e9)))
        return 0

    # --- unistd.h and friends (POSIX) ---------------------------------------------------

    def write(self, fd, buf, n):
        n = int(n)
        if n <= 0:
            return 0
        return self.stdio.raw_write(int(fd), self._rb(buf, n))

    def read(self, fd, buf, n):
        n = int(n)
        if n <= 0:
            return 0
        try:
            data = self.stdio.raw_read(int(fd), n)
        except OSError as e:
            return self._err(e)
        if data:
            self._wb(buf, data)
        return len(data)

    def usleep(self, us):
        _time.sleep(max(int(us), 0) / 1e6)
        return 0

    def sleep(self, s):
        _time.sleep(max(int(s), 0))
        return 0

    def nanosleep(self, req, rem=0):
        sec, nsec = struct.unpack("<qq", self._rb(req, 16))
        _time.sleep(max(sec + nsec / 1e9, 0))
        if rem:
            self._wb(rem, b"\0" * 16)
        return 0

    def getpid(self):
        return os.getpid()

    def getppid(self):
        return os.getppid()

    def getuid(self):
        return os.getuid() if hasattr(os, "getuid") else 0

    def geteuid(self):
        return os.geteuid() if hasattr(os, "geteuid") else 0

    def getgid(self):
        return os.getgid() if hasattr(os, "getgid") else 0

    def isatty(self, fd):
        try:
            return 1 if os.isatty(int(fd)) else 0
        except OSError:
            return 0

    def open(self, path, flags, mode=0o666):
        try:
            return self.stdio.raw_open(self._rc(path).decode("latin1"), int(flags), int(mode))
        except OSError as e:
            return self._err(e)

    def creat(self, path, mode):
        return self.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)

    def close(self, fd):
        try:
            return self.stdio.raw_close(int(fd))
        except OSError as e:
            return self._err(e)

    def lseek(self, fd, off, whence):
        try:
            return os.lseek(int(fd), int(off), int(whence))
        except OSError as e:
            return self._err(e)

    def unlink(self, path):
        try:
            os.unlink(self._rc(path).decode("latin1"))
            return 0
        except OSError as e:
            return self._err(e)

    def access(self, path, mode):
        return 0 if os.access(self._rc(path).decode("latin1"), int(mode)) else -1

    def _exit(self, code):
        self._exit_noflush(int(code) & 0xFF)

    def system(self, cmd):
        if not cmd:
            return 1
        return os.system(self._rc(cmd).decode("latin1"))

    def getcwd(self, buf, size):
        cwd = os.getcwd().encode("latin1", "replace") + b"\0"
        if not buf:
            buf = self._malloc(max(len(cwd), int(size)))
        elif len(cwd) > int(size):
            self._set_errno(34)  # ERANGE
            return 0
        self._wb(buf, cwd)
        return buf

    def realpath(self, path, resolved):
        try:
            p = os.path.realpath(self._rc(path).decode("latin1"), strict=True)
        except (OSError, TypeError):
            try:
                p = os.path.realpath(self._rc(path).decode("latin1"))
                if not os.path.exists(p):
                    self._set_errno(2)
                    return 0
            except OSError as e:
                return 0 if self._err(e) else 0
        b = p.encode("latin1", "replace") + b"\0"
        if not resolved:
            resolved = self._malloc(max(len(b), 4096))
        self._wb(resolved, b)
        return resolved

    def remove(self, path):
        p = self._rc(path).decode("latin1")
        try:
            if os.path.isdir(p):
                os.rmdir(p)
            else:
                os.unlink(p)
            return 0
        except OSError as e:
            return self._err(e)

    def fdopen(self, fd, mode):
        return self.stdio.fdopen(fd, self._rc(mode).decode("latin1"))

    # --- string.h / strings.h extras -----------------------------------------------------

    def _tok_step(self, p, delim):
        if not p:
            return 0, 0
        s = self._rc(p)
        d = set(self._rc(delim))
        i = 0
        while i < len(s) and s[i] in d:
            i += 1
        if i == len(s):
            return 0, 0
        j = i
        while j < len(s) and s[j] not in d:
            j += 1
        if j < len(s):
            self._wb(p + j, b"\0")
            nxt = p + j + 1
        else:
            nxt = 0
        return p + i, nxt

    def strtok(self, s, delim):
        tok, self._tok = self._tok_step(s if s else self._tok, delim)
        return tok

    def strtok_r(self, s, delim, saveptr):
        start = s if s else self._rint(saveptr, 8, False)
        tok, nxt = self._tok_step(start, delim)
        self._wint(saveptr, nxt, 8, False)
        return tok

    def strcasecmp(self, a, b):
        x, y = self._rc(a).lower(), self._rc(b).lower()
        return (x > y) - (x < y)

    def strncasecmp(self, a, b, n):
        n = int(n)
        x, y = self._rc(a)[:n].lower(), self._rc(b)[:n].lower()
        return (x > y) - (x < y)

    def strndup(self, s, n):
        data = self._rc(s)[:int(n)]
        p = self._malloc(len(data) + 1)
        if p:
            self._wb(p, data + b"\0")
        return p

    def errno_location(self):
        if not self._errno_ptr:
            p = self._alloc_static(4)
            if p:
                self._wb(p, b"\x00\x00\x00\x00")
            self._errno_ptr = p
        return self._errno_ptr

    def set_errno_mem(self, code):
        if self._errno_ptr:
            self._wint(self._errno_ptr, int(code), 4, True)

    def longjmp(self, buf, val=1):
        raise LongJmp(buf, val)

    def strtod(self, p, endp=0):
        b = self._rc(p)
        m = _FLT_RE.match(b)
        if not m:
            if endp:
                self._wint(endp, p, 8, False)
            return 0.0
        s = m.group(1).decode("latin1")
        sl = s.lower()
        try:
            if sl.startswith(("0x", "+0x", "-0x")):
                val = float.fromhex(s)
            elif sl.startswith(("nan", "+nan", "-nan")):
                val = float("nan")
            else:
                val = float(s)
        except OverflowError:
            self._set_errno(34)  # ERANGE
            val = float("-inf") if s.startswith("-") else float("inf")
        if endp:
            self._wint(endp, p + m.end(), 8, False)
        return val

    strtof = strtod
    strtold = strtod

    def _parse_int(self, p, endp, base, signed):
        b = self._rc(p)
        n = len(b)
        i = 0
        while i < n and b[i] in b" \t\n\r\v\f":
            i += 1
        neg = False
        if i < n and b[i] in (43, 45):  # '+' / '-'
            neg = (b[i] == 45)
            i += 1
        base = int(base)
        if base == 0:
            if i + 1 < n and b[i] == 48 and b[i + 1] in (120, 88):
                base = 16
                i += 2
            elif i < n and b[i] == 48:
                base = 8
            else:
                base = 10
        elif base == 16 and i + 1 < n and b[i] == 48 and b[i + 1] in (120, 88):
            i += 2
        start = i
        val = 0
        while i < n:
            ch = b[i]
            if 48 <= ch <= 57:
                d = ch - 48
            elif 65 <= ch <= 90:
                d = ch - 55
            elif 97 <= ch <= 122:
                d = ch - 87
            else:
                break
            if d >= base:
                break
            val = val * base + d
            i += 1
        if i == start:
            if endp:
                self._wint(endp, p, 8, False)
            return 0
        if endp:
            self._wint(endp, p + i, 8, False)
        if neg:
            val = -val
        if signed:
            if val > (1 << 63) - 1:
                self._set_errno(34)
                return (1 << 63) - 1
            if val < -(1 << 63):
                self._set_errno(34)
                return -(1 << 63)
            return val
        return val & 0xffffffffffffffff

    def strtol(self, p, endp=0, base=10):
        return self._parse_int(p, endp, base, True)

    strtoll = strtol

    def strtoul(self, p, endp=0, base=10):
        return self._parse_int(p, endp, base, False)

    strtoull = strtoul

    def getenv(self, name_p):
        key = self._rc(name_p).decode("latin1")
        val = os.environ.get(key)
        if val is None:
            return 0
        raw = val.encode("utf-8") + b"\x00"
        cached = self._env_cache.get(key)
        if cached is not None and cached[1] == raw:
            return cached[0]
        p = self._malloc(len(raw))
        if not p:
            return 0
        self._wb(p, raw)
        self._env_cache[key] = (p, raw)
        return p

    def qsort(self, base, nmemb, size, cmp_fn):
        nmemb = int(nmemb)
        size = int(size)
        if nmemb <= 1 or size <= 0:
            return
        elems = [self._rb(base + i * size, size) for i in range(nmemb)]
        a_buf = self._malloc(size)
        b_buf = self._malloc(size)
        def _cmp(x, y):
            self._wb(a_buf, x)
            self._wb(b_buf, y)
            return cmp_fn(a_buf, b_buf)
        elems.sort(key=cmp_to_key(_cmp))
        for i, e in enumerate(elems):
            self._wb(base + i * size, e)

    def strcpy(self, d, s):
        self._wb(d, self._rc(s) + b"\x00")
        return d

    def strncpy(self, d, s, n):
        n = int(n)
        b = self._rc(s)[:n]
        self._wb(d, b + b"\x00" * (n - len(b)))
        return d

    def strcat(self, d, s):
        dl = len(self._rc(d))
        self._wb(d + dl, self._rc(s) + b"\x00")
        return d

    def strrchr(self, p, c):
        b = self._rc(p)
        c &= 0xff
        if c == 0:
            return p + len(b)
        i = b.rfind(bytes([c]))
        return p + i if i >= 0 else 0

    def strdup(self, s):
        data = self._rc(s)
        p = self._malloc(len(data) + 1)
        if p:
            self._wb(p, data + b"\x00")
        return p

    def memcmp(self, a, b, n):
        n = int(n)
        ba = self._rb(a, n)
        bb = self._rb(b, n)
        return 0 if ba == bb else (-1 if ba < bb else 1)

    def memchr(self, p, c, n):
        b = self._rb(p, int(n))
        i = b.find(bytes([c & 0xff]))
        return p + i if i >= 0 else 0

    def signal(self, sig, handler):
        return 0

    def sigemptyset(self, s):
        return 0

    def sigaction(self, sig, act, old):
        return 0

    def sem_init(self, sem, pshared, value):
        return 0

    def sem_wait(self, sem):
        return 0

    def sem_post(self, sem):
        return 0

    def sem_destroy(self, sem):
        return 0

    def memmove(self, d, s, n):
        n = int(n)
        if n > 0:
            self._wb(d, self._rb(s, n))
        return d

    def strpbrk(self, s, accept):
        b = self._rc(s)
        acc = set(self._rc(accept))
        for i, ch in enumerate(b):
            if ch in acc:
                return s + i
        return 0

    def strerror(self, errnum):
        try:
            msg = os.strerror(int(errnum)).encode("utf-8", "replace")
        except (ValueError, OSError):
            msg = f"Unknown error {int(errnum)}".encode("ascii")
        buf = getattr(self, "_strerror_buf", 0)
        if not buf:
            buf = self._strerror_buf = self._alloc_static(128)
        msg = msg[:127]
        self._wb(buf, msg + b"\x00")
        return buf

    def isalnum(self, c):
        c = int(c)
        return 1 if 0 <= c < 128 and chr(c).isalnum() else 0

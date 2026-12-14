"""Memory-model-independent byte-level C stdio and printf core.

Shared single source of truth for cpyast, otcc_py, and pcc.

Compiler adapter interface (passed to Stdio or format_*):
  read_cstr(ptr) -> bytes      Read NUL-terminated C string from target memory.
  read_bytes(ptr, n) -> bytes  Read n raw bytes from target memory (for fwrite).
  write_bytes(ptr, data) -> None
                               Write raw bytes to target memory (sprintf/fgets/fread).
  on_error(msg: str) -> None   Optional fatal error hook (default: raise RuntimeError).
  set_errno(code: int) -> None Optional errno setter (default: no-op).
"""

import math
import os
import struct
import sys

BUF_SIZE = 65536  # чтение stdin кусками и буфер в режиме capture
BUFSIZ = 8192     # glibc: размер буфера, если st_blksize не узнать
_IOFBF, _IOLBF, _IONBF = 0, 1, 2  # режимы setvbuf, значения glibc
_FMT_CACHE_MAX = 512
_FMT_CACHE = {}

_S_F64_PACK = struct.Struct("<d").pack
_S_U64_UNPACK = struct.Struct("<Q").unpack


def _default_on_error(msg):
    raise RuntimeError(msg)


def _default_set_errno(code):
    return None


def _detect_block_size():
    """Размер блока stdout как у glibc: st_blksize потока (пайп, файл -- 4096)."""
    try:
        bs = os.fstat(sys.stdout.fileno()).st_blksize
    except Exception:
        bs = 0
    return bs if bs and bs > 0 else BUFSIZ


def _detect_line_buffered():
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def _hex_round_up(raw, prec, lead, frac):
    if prec >= len(raw):
        return False
    digit = raw[prec]
    if digit < "8":
        return False
    if digit > "8" or any(c != "0" for c in raw[prec + 1 :]):
        return True
    if prec == 0:
        return (lead & 1) == 1
    return (int(frac[-1], 16) & 1) == 1


def _hex_float(x, prec, alt):
    """glibc %a formatter: prec < 0 is shortest exact hex; prec >= 0 rounds half to even."""
    bits = _S_U64_UNPACK(_S_F64_PACK(float(x)))[0]
    bexp = (bits >> 52) & 0x7FF
    mant = bits & ((1 << 52) - 1)
    if bexp == 0 and mant == 0:
        exp = 0
        lead = 0
        raw = ""
    elif bexp == 0:
        exp = -1022
        lead = 0
        raw = f"{mant:013x}"
    else:
        exp = bexp - 1023
        lead = 1
        raw = f"{mant:013x}"
    if prec < 0:
        frac = raw.rstrip("0")
        if not frac:
            return f"0x{lead:x}.p{exp:+d}" if alt else f"0x{lead:x}p{exp:+d}"
        return f"0x{lead:x}.{frac}p{exp:+d}"
    if prec == 0:
        round_up = _hex_round_up(raw, 0, lead, "")
        frac = ""
    elif len(raw) <= prec:
        round_up = False
        frac = raw + "0" * (prec - len(raw))
    else:
        frac = raw[:prec]
        round_up = _hex_round_up(raw, prec, lead, frac)
    if round_up:
        if prec == 0:
            lead += 1
        else:
            n = int(frac, 16) + 1
            if n >= (1 << (4 * prec)):
                lead += 1
                frac = "0" * prec
            else:
                frac = f"{n:0{prec}x}"
    if prec == 0:
        return f"0x{lead:x}.p{exp:+d}" if alt else f"0x{lead:x}p{exp:+d}"
    return f"0x{lead:x}.{frac}p{exp:+d}"


def _pad_raw(raw, flags, width):
    if width is None or len(raw) >= width:
        return raw
    pad = b" " * (width - len(raw))
    return raw + pad if "-" in flags else pad + raw


def _pad_num_parts(prefix, body, flags, width, allow_zero):
    raw = (prefix + body).encode("latin1")
    if width is None or len(raw) >= width:
        return raw
    pad = width - len(raw)
    if "-" in flags:
        return raw + b" " * pad
    if allow_zero and "0" in flags:
        return (prefix + "0" * pad + body).encode("latin1")
    return b" " * pad + raw


def parse_fmt(raw):
    """Parse a C printf format (bytes or str) into a tuple of literal bytes and spec tuples.

    Each element is either:
      - bytes: literal chunk (already unescaped for %%)
      - tuple: (spec, length, flags, width, prec)
        where width/prec are None, int, or '*'.
    """
    if isinstance(raw, str):
        raw = raw.encode("latin1")
    parts = []
    lit = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != 37:  # '%'
            j = raw.find(37, i)
            if j < 0:
                lit.extend(raw[i:])
                break
            lit.extend(raw[i:j])
            i = j
            continue
        if i + 1 >= n:
            lit.append(37)
            break
        if raw[i + 1] == 37:
            lit.append(37)
            i += 2
            continue
        if lit:
            parts.append(bytes(lit))
            lit.clear()
        j = i + 1
        flags = ""
        while j < n and raw[j] in b"-+ #0":
            c = chr(raw[j])
            if c not in flags:
                flags += c
            j += 1
        width = None
        if j < n and raw[j] == 42:  # '*'
            width = "*"
            j += 1
        else:
            ws = j
            while j < n and 48 <= raw[j] <= 57:
                j += 1
            if j > ws:
                width = int(raw[ws:j])
        prec = None
        if j < n and raw[j] == 46:  # '.'
            j += 1
            if j < n and raw[j] == 42:  # '*'
                prec = "*"
                j += 1
            else:
                ps = j
                while j < n and 48 <= raw[j] <= 57:
                    j += 1
                prec = int(raw[ps:j]) if j > ps else 0
        length = ""
        if j + 1 < n and raw[j : j + 2] in (b"hh", b"ll"):
            length = raw[j : j + 2].decode("ascii")
            j += 2
        elif j < n and raw[j] in b"hlLzjt":
            length = chr(raw[j])
            j += 1
        if j >= n:
            parts.append(("__trunc__", "", "", None, None))
            break
        spec = chr(raw[j])
        parts.append((spec, length, flags, width, prec))
        i = j + 1
    if lit:
        parts.append(bytes(lit))
    return tuple(parts)


def format_parsed(parsed, args, read_cstr, mlong=64, on_error=None):
    """Format arguments using a pre-parsed format tuple from parse_fmt()."""
    if on_error is None:
        on_error = _default_on_error
    out = bytearray()
    ai = 0
    nargs = len(args)
    for item in parsed:
        if isinstance(item, bytes):
            out.extend(item)
            continue
        spec, length, flags, width, prec = item
        if spec == "__trunc__":
            on_error("truncated format string")
            return bytes(out)
        if width == "*":
            if ai >= nargs:
                on_error(f"missing printf width argument for %{spec}")
                return bytes(out)
            w = int(args[ai])
            ai += 1
            if w < 0:
                if "-" not in flags:
                    flags = flags + "-"
                w = -w
            width = w
        if prec == "*":
            if ai >= nargs:
                on_error(f"missing printf precision argument for %{spec}")
                return bytes(out)
            pr = int(args[ai])
            ai += 1
            prec = None if pr < 0 else pr
        if ai >= nargs:
            on_error(f"missing printf argument for %{spec}")
            return bytes(out)
        arg = args[ai]
        ai += 1

        if spec in ("d", "i"):
            if length == "hh":
                bits = 8
            elif length == "h":
                bits = 16
            elif length in ("ll", "j"):
                bits = 64
            elif length in ("l", "z", "t"):
                bits = mlong
            else:
                bits = 32
            mask = (1 << bits) - 1
            v = int(arg) & mask
            sign_bit = 1 << (bits - 1)
            if v >= sign_bit:
                v -= 1 << bits
            if v < 0:
                prefix = "-"
                av = -v
            elif "+" in flags:
                prefix = "+"
                av = v
            elif " " in flags:
                prefix = " "
                av = v
            else:
                prefix = ""
                av = v
            if av == 0 and prec == 0:
                body = ""
            else:
                body = str(av)
                if prec is not None and len(body) < prec:
                    body = "0" * (prec - len(body)) + body
            out.extend(_pad_num_parts(prefix, body, flags, width, allow_zero=(prec is None)))
        elif spec in ("u", "x", "X", "o"):
            if length == "hh":
                bits = 8
            elif length == "h":
                bits = 16
            elif length in ("ll", "j"):
                bits = 64
            elif length in ("l", "z", "t"):
                bits = mlong
            else:
                bits = 32
            v = int(arg) & ((1 << bits) - 1)
            if v == 0 and prec == 0:
                body = "0" if (spec == "o" and "#" in flags) else ""
                prefix = ""
            else:
                if spec == "u":
                    body = str(v)
                    prefix = ""
                elif spec == "o":
                    body = format(v, "o")
                    prefix = ""
                    if prec is not None and len(body) < prec:
                        body = "0" * (prec - len(body)) + body
                    if "#" in flags and (not body or body[0] != "0"):
                        body = "0" + body
                else:
                    body = format(v, "x" if spec == "x" else "X")
                    if prec is not None and len(body) < prec:
                        body = "0" * (prec - len(body)) + body
                    prefix = ("0x" if spec == "x" else "0X") if ("#" in flags and v != 0) else ""
                if spec == "u" and prec is not None and len(body) < prec:
                    body = "0" * (prec - len(body)) + body
            out.extend(_pad_num_parts(prefix, body, flags, width, allow_zero=(prec is None)))
        elif spec == "c":
            out.extend(_pad_raw(bytes([int(arg) & 255]), flags, width))
        elif spec == "s":
            if isinstance(arg, bytes):
                data = arg
            elif isinstance(arg, str):
                data = arg.encode("latin1")
            elif arg == 0 or arg is None:
                data = b"(null)" if (prec is None or prec >= 6) else b""
            else:
                data = read_cstr(arg)
            if prec is not None:
                data = data[:prec]
            out.extend(_pad_raw(data, flags, width))
        elif spec == "p":
            iv = 0 if arg is None else int(arg)
            if iv == 0:
                data = b"(nil)"
            else:
                data = f"0x{iv & 0xFFFFFFFFFFFFFFFF:x}".encode("ascii")
            out.extend(_pad_raw(data, flags, width))
        elif spec in ("f", "F", "e", "E", "g", "G", "a", "A"):
            x = float(arg)
            upper = spec in ("F", "E", "G", "A")
            is_special = False
            if x != x:
                body = "NAN" if upper else "nan"
                neg = False
                is_special = True
            elif math.isinf(x):
                body = "INF" if upper else "inf"
                neg = x < 0
                is_special = True
            else:
                neg = x < 0 or (x == 0.0 and math.copysign(1.0, x) < 0)
                ax = -x if neg else x
                if spec in ("a", "A"):
                    body = _hex_float(ax, -1 if prec is None else prec, "#" in flags)
                else:
                    p = 6 if prec is None else prec
                    alt = "#" if "#" in flags else ""
                    if spec in ("f", "F"):
                        body = format(ax, f"{alt}.{p}f")
                    elif spec in ("e", "E"):
                        body = format(ax, f"{alt}.{p}e")
                    else:
                        gp = 1 if p == 0 else p
                        body = format(ax, f"{alt}.{gp}g")
                if upper:
                    body = body.upper()
            if neg:
                prefix = "-"
            elif "+" in flags:
                prefix = "+"
            elif " " in flags:
                prefix = " "
            else:
                prefix = ""
            if spec in ("a", "A") and not is_special:
                # 0x/0X prefix stays before 0-padding
                prefix = prefix + body[:2]
                body = body[2:]
            out.extend(_pad_num_parts(prefix, body, flags, width, allow_zero=(not is_special)))
        else:
            on_error(f"unsupported format %{spec}")
            return bytes(out)
    return bytes(out)


def format_c(fmt, args, read_cstr, mlong=64, on_error=None):
    """Format C printf call from a C pointer, bytes, or str format."""
    if isinstance(fmt, bytes):
        raw = fmt
    elif isinstance(fmt, str):
        raw = fmt.encode("latin1")
    else:
        raw = read_cstr(fmt)
    parsed = _FMT_CACHE.get(raw)
    if parsed is None:
        parsed = parse_fmt(raw)
        if len(_FMT_CACHE) >= _FMT_CACHE_MAX:
            _FMT_CACHE.clear()
        _FMT_CACHE[raw] = parsed
    return format_parsed(parsed, args, read_cstr, mlong=mlong, on_error=on_error)


class FileObj:
    __slots__ = ("kind", "fh", "eof", "err", "pushback")

    def __init__(self, kind, fh=None):
        self.kind = kind  # "in" | "out" | "err" | "file"
        self.fh = fh
        self.eof = False
        self.err = False
        self.pushback = []


class Stdio:
    """Byte-level C stdio engine with C-style buffering, SIGPIPE handling, and FILE* table."""

    def __init__(
        self,
        read_cstr,
        read_bytes,
        write_bytes,
        *,
        on_error=None,
        set_errno=None,
        mlong=64,
        line_buffered=None,
        capture=False,
        stdin_bytes=b"",
        stdin_stream=None,
    ):
        self._read_cstr = read_cstr
        self._read_bytes = read_bytes
        self._write_bytes = write_bytes
        self._on_error = on_error if on_error is not None else _default_on_error
        self._set_errno = set_errno if set_errno is not None else _default_set_errno
        self.mlong = 32 if mlong == 32 else 64
        self._capture = bool(capture)
        self._lb = _detect_line_buffered() if line_buffered is None else bool(line_buffered)
        self._bs = BUF_SIZE if self._capture else _detect_block_size()
        self._out = bytearray()
        self.out_captured = bytearray()
        self.err_captured = bytearray()
        self._in_buf = bytes(stdin_bytes) if stdin_bytes else b""
        self._in_pos = 0
        self._in_len = len(self._in_buf)
        self._stdin_stream = stdin_stream
        self.cstdin = 1
        self.stdout = 2
        self.stderr = 3
        self._files = {
            1: FileObj("in"),
            2: FileObj("out"),
            3: FileObj("err"),
        }
        self._next_fid = 4

    def set_line_buffered(self, on=True):
        self._lb = bool(on)

    def reset_streams(self, *, stdin_bytes=b"", stdin_stream=None, capture=None, line_buffered=None):
        self.close_files()
        self._out.clear()
        self.out_captured.clear()
        self.err_captured.clear()
        self._in_buf = bytes(stdin_bytes) if stdin_bytes else b""
        self._in_pos = 0
        self._in_len = len(self._in_buf)
        self._stdin_stream = stdin_stream
        if capture is not None:
            self._capture = bool(capture)
        if line_buffered is not None:
            self._lb = bool(line_buffered)
        elif not self._capture:
            self._lb = _detect_line_buffered()
        self._bs = BUF_SIZE if self._capture else _detect_block_size()
        self._files = {
            1: FileObj("in"),
            2: FileObj("out"),
            3: FileObj("err"),
        }
        self._next_fid = 4

    def setvbuf(self, f, buf, mode, size):
        """setvbuf: _IOFBF -- блоками size (с buf == NULL -- st_blksize, как glibc), _IOLBF -- построчно,
        _IONBF -- без буфера. Действует на stdout; stderr у нас всегда без
        буфера, у файлов fopen -- буфер Python. Можно звать и после вывода:
        накопленное сначала сбрасывается."""
        mode = int(mode)
        if mode not in (_IOFBF, _IOLBF, _IONBF):
            return -1
        fo = self._fobj(f)
        if fo is None:
            return -1
        if f == 2 or fo.kind == "out":
            self.flush_out()
            if mode == _IONBF:
                self._lb, self._bs = False, 1
            else:
                self._lb = mode == _IOLBF
                size = int(size)
                if buf and size > 0:  # как glibc: при buf == NULL size не учитывается
                    self._bs = size
                elif self._bs <= 1:
                    self._bs = BUF_SIZE if self._capture else _detect_block_size()
        return 0

    def setbuf(self, f, buf):
        return self.setvbuf(f, buf, _IOFBF if buf else _IONBF, BUFSIZ if buf else 0)

    def setlinebuf(self, f):
        return self.setvbuf(f, 0, _IOLBF, 0)

    def _fobj(self, f):
        if isinstance(f, int):
            return self._files.get(f)
        if isinstance(f, FileObj):
            return f
        return None

    def flush_out(self):
        out = self._out
        if not out:
            return
        if self._capture:
            self.out_captured.extend(out)
            del out[:]
            return
        try:
            sys.stdout.buffer.write(out)
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            del out[:]
            try:
                fd = sys.stdout.fileno()
                dn = os.open(os.devnull, os.O_WRONLY)
                os.dup2(dn, fd)
                os.close(dn)
            except Exception:
                pass
            sys.exit(141)
        del out[:]

    # --- POSIX fd I/O (libpy/libc.py): past the stdio buffers, as in C --------------------

    def raw_write(self, fd, data):
        """write(fd): bypasses the stdout buffer -- what is buffered goes out later, as in C."""
        if fd == 1 or fd == 2:
            if self._capture:
                (self.out_captured if fd == 1 else self.err_captured).extend(data)
                return len(data)
            try:
                return os.write((sys.stdout if fd == 1 else sys.stderr).fileno(), data)
            except BrokenPipeError:
                if fd == 1:
                    del self._out[:]
                    sys.exit(141)
                return -1
        return os.write(fd, data)

    def raw_read(self, fd, n):
        """read(fd): stdin takes what the stdio buffer already holds first, then the stream."""
        if fd != 0:
            return os.read(fd, n)
        out = bytearray()
        pb = self._files[1].pushback
        while pb and len(out) < n:
            out.append(pb.pop())
        if len(out) < n and self._in_pos < self._in_len:
            take = min(n - len(out), self._in_len - self._in_pos)
            out += self._in_buf[self._in_pos:self._in_pos + take]
            self._in_pos += take
        if out:
            return bytes(out)
        if self._out:
            self.flush_out()
        stream = self._stdin_stream
        if stream is not None:
            read1 = getattr(stream, "read1", None)
            data = read1(n) if read1 is not None else stream.read(n)
            return bytes(data or b"")
        if self._capture:
            return b""
        return os.read(0, n)

    def raw_open(self, path, flags, mode):
        return os.open(path, flags, mode)

    def raw_close(self, fd):
        if fd <= 2:
            return 0
        os.close(fd)
        return 0

    def write_stdout(self, data):
        out = self._out
        out.extend(data)
        if (self._lb and 10 in data) or len(out) >= self._bs:
            self.flush_out()
        return len(data)

    def write_stderr(self, data):
        if self._out:
            self.flush_out()
        if self._capture:
            self.err_captured.extend(data)
            return len(data)
        try:
            sys.stderr.buffer.write(data)
            sys.stderr.buffer.flush()
        except BrokenPipeError:
            pass
        return len(data)

    def write_stream(self, dest, data):
        if dest == 2:
            return self.write_stdout(data)
        if dest == 3:
            return self.write_stderr(data)
        fo = self._fobj(dest)
        if fo is None:
            self._on_error("bad FILE*")
            return 0
        if fo.kind == "out":
            return self.write_stdout(data)
        if fo.kind == "err":
            return self.write_stderr(data)
        if fo.kind == "file" and fo.fh is not None:
            fo.fh.write(data)
            return len(data)
        self._on_error("bad FILE*")
        return 0

    def putchar(self, c):
        b = int(c) & 255
        out = self._out
        out.append(b)
        if (self._lb and b == 10) or len(out) >= self._bs:
            self.flush_out()
        return b

    def fputc(self, c, f):
        b = int(c) & 255
        if f == 2:
            out = self._out
            out.append(b)
            if (self._lb and b == 10) or len(out) >= self._bs:
                self.flush_out()
            return b
        self.write_stream(f, bytes([b]))
        return b

    def puts(self, s):
        data = self._read_cstr(s) + b"\n"
        self.write_stdout(data)
        return 0

    def puts_lit(self, data):
        """Fast path for puts("literal"): data already includes trailing newline."""
        self.write_stdout(data)
        return 0

    def fputs(self, s, f):
        data = self._read_cstr(s)
        self.write_stream(f, data)
        return 0

    def fputs_lit(self, data, f):
        """Fast path for fputs("literal", stream)."""
        self.write_stream(f, data)
        return 0

    def _refill_stdin(self):
        if self._out:
            self.flush_out()
        stream = self._stdin_stream
        if stream is None:
            return False
        read1 = getattr(stream, "read1", None)
        buf = read1(BUF_SIZE) if read1 is not None else stream.read(BUF_SIZE)
        if not buf:
            self._stdin_stream = None
            self._in_buf = b""
            self._in_pos = 0
            self._in_len = 0
            return False
        self._in_buf = buf if isinstance(buf, bytes) else bytes(buf)
        self._in_pos = 0
        self._in_len = len(self._in_buf)
        return True

    def getchar(self):
        pb = self._files[1].pushback
        if pb:
            return pb.pop()
        pos = self._in_pos
        if pos < self._in_len:
            c = self._in_buf[pos]
            self._in_pos = pos + 1
            return c
        if not self._refill_stdin():
            self._files[1].eof = True
            return -1
        c = self._in_buf[0]
        self._in_pos = 1
        return c

    def fgetc(self, f):
        if f == 1:
            return self.getchar()
        fo = self._fobj(f)
        if fo is None:
            self._on_error("fgetc of bad FILE")
            return -1
        if fo.pushback:
            return fo.pushback.pop()
        if fo.kind in ("in", "out"):
            c = self.getchar()
            if c < 0:
                fo.eof = True
            return c
        if fo.fh is None:
            self._on_error("fgetc of bad FILE")
            return -1
        b = fo.fh.read(1)
        if not b:
            fo.eof = True
            return -1
        return b[0]

    def ungetc(self, c, f):
        c = int(c)
        if c == -1:
            return -1
        fo = self._fobj(f)
        if fo is None:
            return -1
        fo.eof = False
        fo.pushback.append(c & 255)
        return c & 255

    def fgets(self, s, size, f):
        """fgets: строка целиком срезами буфера (bytes.find / readline на C),
        а не побайтно через fgetc. Байты и флаг EOF -- как у побайтного."""
        size = int(size)
        if size <= 0:
            return 0
        fo = self._fobj(f)
        if fo is None:
            self._on_error("fgets of bad FILE")
            return 0
        lim = size - 1
        out = bytearray()
        done = False
        pb = fo.pushback
        while pb and len(out) < lim:          # сначала возвращённое ungetc
            c = pb.pop()
            out.append(c)
            if c == 10:
                done = True
                break
        if not done and len(out) < lim:
            if fo.kind == "in":
                while True:
                    pos, ln = self._in_pos, self._in_len
                    if pos >= ln:
                        if not self._refill_stdin():
                            fo.eof = True
                            break
                        continue
                    end = pos + (lim - len(out))
                    if end > ln:
                        end = ln
                    buf = self._in_buf
                    i = buf.find(b"\n", pos, end)
                    if i >= 0:
                        out += buf[pos:i + 1]
                        self._in_pos = i + 1
                        break
                    out += buf[pos:end]
                    self._in_pos = end
                    if len(out) >= lim:
                        break
            elif fo.kind == "file" and fo.fh is not None:
                want = lim - len(out)
                line = fo.fh.readline(want)
                if len(line) < want and not line.endswith(b"\n"):
                    fo.eof = True
                out += line
            else:
                while len(out) < lim:
                    c = self.fgetc(f)
                    if c < 0:
                        break
                    out.append(c)
                    if c == 10:
                        break
        if not out:
            return 0
        out.append(0)
        self._write_bytes(s, bytes(out))
        return s

    def fread(self, ptr, size, nmemb, f):
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        fo = self._fobj(f)
        if fo is None:
            self._on_error("fread of bad FILE")
            return 0
        out = bytearray()
        while fo.pushback and len(out) < need:
            out.append(fo.pushback.pop())
        rem = need - len(out)
        if rem > 0:
            if fo.kind in ("in", "out"):
                while rem > 0:
                    avail = self._in_len - self._in_pos
                    if avail > 0:
                        take = rem if rem < avail else avail
                        out.extend(self._in_buf[self._in_pos : self._in_pos + take])
                        self._in_pos += take
                        rem -= take
                    else:
                        if not self._refill_stdin():
                            fo.eof = True
                            break
            elif fo.fh is not None:
                data = fo.fh.read(rem)
                if len(data) < rem:
                    fo.eof = True
                out.extend(data)
            else:
                self._on_error("fread of bad FILE")
        if not out:
            return 0
        self._write_bytes(ptr, bytes(out))
        return len(out) // size if size else 0

    def fwrite(self, ptr, size, nmemb, f):
        size, nmemb = int(size), int(nmemb)
        need = size * nmemb
        if need <= 0:
            return 0
        data = self._read_bytes(ptr, need)
        self.write_stream(f, data)
        return nmemb

    def fopen(self, path, mode):
        p = self._read_cstr(path).decode("latin1")
        m = self._read_cstr(mode).decode("latin1")
        if "b" not in m:
            m += "b"
        try:
            fh = open(p, m)
        except OSError as exc:
            self._set_errno(exc.errno or 2)
            return 0
        fid = self._next_fid
        self._next_fid += 1
        self._files[fid] = FileObj("file", fh)
        return fid

    def fdopen(self, fd, mode):
        m = self._read_cstr(mode).decode("latin1") if not isinstance(mode, str) else mode
        if "b" not in m:
            m += "b"
        fd = int(fd)
        if fd in (0, 1, 2):
            return {0: 1, 1: 2, 2: 3}[fd]
        try:
            fh = os.fdopen(fd, m)
        except OSError as exc:
            self._set_errno(exc.errno or 9)
            return 0
        fid = self._next_fid
        self._next_fid += 1
        self._files[fid] = FileObj("file", fh)
        return fid

    def fclose(self, f):
        fo = self._fobj(f)
        if fo is not None and fo.fh is not None:
            fo.fh.close()
            fo.fh = None
            return 0
        if fo is not None and fo.kind == "out":
            self.flush_out()
            return 0
        return -1

    def fflush(self, f):
        if f == 0 or f is None:
            self.flush_out()
            for fo in self._files.values():
                if fo.fh is not None:
                    try:
                        fo.fh.flush()
                    except OSError:
                        pass
            return 0
        if f == 2:
            self.flush_out()
            return 0
        if f == 3:
            if not self._capture:
                try:
                    sys.stderr.buffer.flush()
                except OSError:
                    pass
            return 0
        fo = self._fobj(f)
        if fo is not None:
            if fo.kind == "out":
                self.flush_out()
            elif fo.fh is not None:
                try:
                    fo.fh.flush()
                except OSError as exc:
                    fo.err = True
                    self._set_errno(exc.errno or 5)
                    return -1
            return 0
        return -1

    def fseek(self, f, offset, whence):
        fo = self._fobj(f)
        if fo is None or fo.fh is None:
            self._set_errno(9)
            return -1
        try:
            fo.fh.seek(int(offset), int(whence))
            fo.eof = False
            fo.pushback.clear()
            return 0
        except OSError as exc:
            fo.err = True
            self._set_errno(exc.errno or 22)
            return -1

    def ftell(self, f):
        fo = self._fobj(f)
        if fo is None or fo.fh is None:
            self._set_errno(9)
            return -1
        try:
            return int(fo.fh.tell()) - len(fo.pushback)
        except OSError as exc:
            fo.err = True
            self._set_errno(exc.errno or 29)
            return -1

    def rewind(self, f):
        fo = self._fobj(f)
        if fo is not None and fo.fh is not None:
            try:
                fo.fh.seek(0, 0)
                fo.eof = False
                fo.err = False
                fo.pushback.clear()
            except OSError:
                pass
        return 0

    def feof(self, f):
        fo = self._fobj(f)
        return 1 if (fo is not None and fo.eof) else 0

    def ferror(self, f):
        fo = self._fobj(f)
        return 1 if (fo is not None and fo.err) else 0

    def clearerr(self, f):
        fo = self._fobj(f)
        if fo is not None:
            fo.eof = False
            fo.err = False
        return 0

    def format(self, fmt, args):
        return format_c(fmt, args, self._read_cstr, mlong=self.mlong, on_error=self._on_error)

    def format_parsed(self, parsed, args):
        return format_parsed(parsed, args, self._read_cstr, mlong=self.mlong, on_error=self._on_error)

    def printf(self, fmt, *args):
        return self.write_stdout(self.format(fmt, args))

    def printf_parsed(self, parsed, *args):
        return self.write_stdout(self.format_parsed(parsed, args))

    def fprintf(self, stream, fmt, *args):
        return self.write_stream(stream, self.format(fmt, args))

    def fprintf_parsed(self, stream, parsed, *args):
        return self.write_stream(stream, self.format_parsed(parsed, args))

    def sprintf(self, dst, fmt, *args):
        data = self.format(fmt, args) + b"\x00"
        self._write_bytes(dst, data)
        return len(data) - 1

    def sprintf_parsed(self, dst, parsed, *args):
        data = self.format_parsed(parsed, args) + b"\x00"
        self._write_bytes(dst, data)
        return len(data) - 1

    def snprintf(self, dst, n, fmt, *args):
        data = self.format(fmt, args)
        n = int(n)
        if n <= 0:
            return len(data)
        self._write_bytes(dst, data[: n - 1] + b"\x00")
        return len(data)

    def _unpack_va(self, fmt, ap):
        raw = self._read_cstr(fmt) if isinstance(fmt, int) else fmt
        parsed = parse_fmt(raw)
        args = []
        p = int(ap)
        for item in parsed:
            if isinstance(item, bytes):
                continue
            spec, _length, _flags, width, prec = item
            if spec == "__trunc__":
                continue
            if width == "*":
                args.append(struct.unpack("<q", self._read_bytes(p, 8))[0])
                p += 8
            if prec == "*":
                args.append(struct.unpack("<q", self._read_bytes(p, 8))[0])
                p += 8
            if spec in ("f", "F", "e", "E", "g", "G", "a", "A"):
                args.append(struct.unpack("<d", self._read_bytes(p, 8))[0])
            else:
                args.append(struct.unpack("<q", self._read_bytes(p, 8))[0])
            p += 8
        return parsed, args

    def vprintf(self, fmt, ap):
        parsed, args = self._unpack_va(fmt, ap)
        return self.write_stdout(self.format_parsed(parsed, args))

    def vfprintf(self, stream, fmt, ap):
        parsed, args = self._unpack_va(fmt, ap)
        return self.write_stream(stream, self.format_parsed(parsed, args))

    def vsprintf(self, dst, fmt, ap):
        parsed, args = self._unpack_va(fmt, ap)
        data = self.format_parsed(parsed, args) + b"\x00"
        self._write_bytes(dst, data)
        return len(data) - 1

    def vsnprintf(self, dst, n, fmt, ap):
        parsed, args = self._unpack_va(fmt, ap)
        data = self.format_parsed(parsed, args)
        n = int(n)
        if n <= 0:
            return len(data)
        self._write_bytes(dst, data[: n - 1] + b"\x00")
        return len(data)

    def snprintf_parsed(self, dst, n, parsed, *args):
        data = self.format_parsed(parsed, args)
        n = int(n)
        if n <= 0:
            return len(data)
        self._write_bytes(dst, data[: n - 1] + b"\x00")
        return len(data)

    def close_files(self):
        self.flush_out()
        for fo in self._files.values():
            if fo.fh is not None:
                try:
                    fo.fh.close()
                except Exception:
                    pass
                fo.fh = None

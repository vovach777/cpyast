"""LibPy math library (C99/glibc x86-64 IEEE-754 semantics).

Single source of truth for otcc_py, cpyast, and pcc.
Top-level functions are pure Python/stdlib wrappers with C99/glibc edge cases
(+-0.0, +-inf, NaN, overflow, domain errors). Optional `Libm` class binds
memory write callbacks (for modf/frexp) and an optional errno hook.
"""

from __future__ import annotations

import math

EDOM = 33
ERANGE = 34

_INF = math.inf
_NAN = math.nan
_copysign = math.copysign
_isinf = math.isinf
_isnan = math.isnan


def _is_odd_int(y: float) -> bool:
    if y != y or _isinf(y) or y != math.trunc(y):
        return False
    if abs(y) >= 9007199254740992.0:  # 2**53: all IEEE-754 doubles are even
        return False
    return (int(abs(y)) & 1) == 1


def _set_err(on_errno, code: int) -> None:
    if on_errno is not None:
        on_errno(code)


def sin(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if _isinf(xf):
        _set_err(on_errno, EDOM)
        return _NAN
    return math.sin(xf)


def cos(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if _isinf(xf):
        _set_err(on_errno, EDOM)
        return _NAN
    return math.cos(xf)


def tan(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if _isinf(xf):
        _set_err(on_errno, EDOM)
        return _NAN
    return math.tan(xf)


def asin(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if xf < -1.0 or xf > 1.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.asin(xf)


def acos(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if xf < -1.0 or xf > 1.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.acos(xf)


def atan(x: float, on_errno=None) -> float:
    return math.atan(float(x))


def atan2(y: float, x: float, on_errno=None) -> float:
    return math.atan2(float(y), float(x))


def sinh(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf
    try:
        return math.sinh(xf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _copysign(_INF, xf)


def cosh(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if _isinf(xf):
        return _INF
    try:
        return math.cosh(xf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _INF


def tanh(x: float, on_errno=None) -> float:
    return math.tanh(float(x))


def exp(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    try:
        return math.exp(xf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _INF


def exp2(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    fn = getattr(math, "exp2", None)
    try:
        return fn(xf) if fn is not None else math.pow(2.0, xf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _INF


def expm1(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or xf == 0.0:
        return xf
    try:
        return math.expm1(xf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _INF


def log(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if xf == 0.0:
        _set_err(on_errno, ERANGE)
        return -_INF
    if xf < 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.log(xf)


def log10(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if xf == 0.0:
        _set_err(on_errno, ERANGE)
        return -_INF
    if xf < 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.log10(xf)


def log2(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf:
        return xf
    if xf == 0.0:
        _set_err(on_errno, ERANGE)
        return -_INF
    if xf < 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.log2(xf)


def log1p(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or xf == 0.0:
        return xf
    if xf == -1.0:
        _set_err(on_errno, ERANGE)
        return -_INF
    if xf < -1.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.log1p(xf)


def pow(x: float, y: float, on_errno=None) -> float:
    af = float(x)
    bf = float(y)
    if bf == 0.0 or af == 1.0:
        return 1.0
    if af != af or bf != bf:
        return _NAN
    if af == -1.0 and _isinf(bf):
        return 1.0
    if af == 0.0 and bf < 0.0:
        if _isinf(bf):
            return _INF
        _set_err(on_errno, ERANGE)
        if _copysign(1.0, af) < 0.0 and _is_odd_int(bf):
            return -_INF
        return _INF
    try:
        return math.pow(af, bf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        if af < 0.0 and _is_odd_int(bf):
            return -_INF
        return _INF
    except ValueError:
        _set_err(on_errno, EDOM)
        return _NAN


def sqrt(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or xf == 0.0:
        return xf
    if xf < 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.sqrt(xf)


def cbrt(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf
    fn = getattr(math, "cbrt", None)
    if fn is not None:
        return fn(xf)
    return _copysign(abs(xf) ** (1.0 / 3.0), xf)


def hypot(x: float, y: float, on_errno=None) -> float:
    af = float(x)
    bf = float(y)
    if _isinf(af) or _isinf(bf):
        return _INF
    if af != af or bf != bf:
        return _NAN
    try:
        r = math.hypot(af, bf)
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _INF
    if _isinf(r):
        _set_err(on_errno, ERANGE)
    return r


def fabs(x: float, on_errno=None) -> float:
    return math.fabs(float(x))


def copysign(x: float, y: float, on_errno=None) -> float:
    return _copysign(float(x), float(y))


def floor(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf
    return float(math.floor(xf))


def ceil(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf
    r = float(math.ceil(xf))
    if r == 0.0 and xf < 0.0:
        return -0.0
    return r


def trunc(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0 or abs(xf) >= 4503599627370496.0:
        return xf
    r = float(math.trunc(xf))
    if r == 0.0 and xf < 0.0:
        return -0.0
    return r


def round(x: float, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0 or abs(xf) >= 4503599627370496.0:
        return xf
    if xf >= 0.0:
        return float(math.floor(xf + 0.5))
    r = float(math.ceil(xf - 0.5))
    return -0.0 if r == 0.0 else r


def fmod(x: float, y: float, on_errno=None) -> float:
    af = float(x)
    bf = float(y)
    if af != af or bf != bf:
        return _NAN
    if _isinf(af) or bf == 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    if af == 0.0:
        return af
    return math.fmod(af, bf)


def remainder(x: float, y: float, on_errno=None) -> float:
    af = float(x)
    bf = float(y)
    if af != af or bf != bf:
        return _NAN
    if _isinf(af) or bf == 0.0:
        _set_err(on_errno, EDOM)
        return _NAN
    return math.remainder(af, bf)


def ldexp(x: float, exp_i: int, on_errno=None) -> float:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf
    try:
        return math.ldexp(xf, int(exp_i))
    except OverflowError:
        _set_err(on_errno, ERANGE)
        return _copysign(_INF, xf)


def frexp_pair(x: float) -> tuple[float, int]:
    xf = float(x)
    if xf != xf or _isinf(xf) or xf == 0.0:
        return xf, 0
    m, e = math.frexp(xf)
    return m, int(e)


def modf_pair(x: float) -> tuple[float, float]:
    xf = float(x)
    if xf != xf:
        return xf, xf
    if _isinf(xf):
        return _copysign(0.0, xf), xf
    return math.modf(xf)


def fmin(x: float, y: float, on_errno=None) -> float:
    a = float(x)
    b = float(y)
    if a != a:
        return b
    if b != b:
        return a
    if a == 0.0 and b == 0.0:
        return a if _copysign(1.0, a) < 0.0 else b
    return a if a < b else b


def fmax(x: float, y: float, on_errno=None) -> float:
    a = float(x)
    b = float(y)
    if a != a:
        return b
    if b != b:
        return a
    if a == 0.0 and b == 0.0:
        return a if _copysign(1.0, a) > 0.0 else b
    return a if a > b else b


def isnan(x: float) -> int:
    return 1 if _isnan(float(x)) else 0


def isinf(x: float) -> int:
    return 1 if _isinf(float(x)) else 0


def isfinite(x: float) -> int:
    return 1 if math.isfinite(float(x)) else 0


def signbit(x: float) -> int:
    return 1 if _copysign(1.0, float(x)) < 0.0 else 0


class Libm:
    """Adapter-bound math library (adds modf/frexp memory writes and errno hook)."""

    __slots__ = ("_write_f64", "_write_i32", "_on_errno")

    def __init__(self, write_f64=None, write_i32=None, on_errno=None):
        self._write_f64 = write_f64
        self._write_i32 = write_i32
        self._on_errno = on_errno

    def sin(self, x): return sin(x, self._on_errno)
    def cos(self, x): return cos(x, self._on_errno)
    def tan(self, x): return tan(x, self._on_errno)
    def asin(self, x): return asin(x, self._on_errno)
    def acos(self, x): return acos(x, self._on_errno)
    def atan(self, x): return atan(x, self._on_errno)
    def atan2(self, y, x): return atan2(y, x, self._on_errno)
    def sinh(self, x): return sinh(x, self._on_errno)
    def cosh(self, x): return cosh(x, self._on_errno)
    def tanh(self, x): return tanh(x, self._on_errno)
    def exp(self, x): return exp(x, self._on_errno)
    def exp2(self, x): return exp2(x, self._on_errno)
    def expm1(self, x): return expm1(x, self._on_errno)
    def log(self, x): return log(x, self._on_errno)
    def log10(self, x): return log10(x, self._on_errno)
    def log2(self, x): return log2(x, self._on_errno)
    def log1p(self, x): return log1p(x, self._on_errno)
    def pow(self, x, y): return pow(x, y, self._on_errno)
    def sqrt(self, x): return sqrt(x, self._on_errno)
    def cbrt(self, x): return cbrt(x, self._on_errno)
    def hypot(self, x, y): return hypot(x, y, self._on_errno)
    def fabs(self, x): return fabs(x, self._on_errno)
    def copysign(self, x, y): return copysign(x, y, self._on_errno)
    def floor(self, x): return floor(x, self._on_errno)
    def ceil(self, x): return ceil(x, self._on_errno)
    def trunc(self, x): return trunc(x, self._on_errno)
    def round(self, x): return round(x, self._on_errno)
    def fmod(self, x, y): return fmod(x, y, self._on_errno)
    def remainder(self, x, y): return remainder(x, y, self._on_errno)
    def ldexp(self, x, e): return ldexp(x, e, self._on_errno)
    def fmin(self, x, y): return fmin(x, y, self._on_errno)
    def fmax(self, x, y): return fmax(x, y, self._on_errno)
    def isnan(self, x): return isnan(x)
    def isinf(self, x): return isinf(x)
    def isfinite(self, x): return isfinite(x)
    def signbit(self, x): return signbit(x)

    def modf(self, x, ip: int) -> float:
        frac, integ = modf_pair(x)
        if ip and self._write_f64 is not None:
            self._write_f64(ip, integ)
        return frac

    def frexp(self, x, exp_p: int) -> float:
        mant, e = frexp_pair(x)
        if exp_p and self._write_i32 is not None:
            self._write_i32(exp_p, e)
        return mant

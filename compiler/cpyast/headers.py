"""Builtin headers. Typedefs and prototypes only — bodies live in the runtime."""

from __future__ import annotations


def limits(mlong: int) -> dict[str, str]:
    long_bits = 64 if mlong != 32 else 32
    def smax(bits: int) -> str:
        return str((1 << (bits - 1)) - 1)
    def smin(bits: int) -> str:
        return str(-(1 << (bits - 1)))
    def umax(bits: int) -> str:
        return str((1 << bits) - 1) + "U"
    L = "L" if long_bits == 64 else ""
    UL = "UL"
    return {
        "CHAR_BIT": "8",
        "SCHAR_MIN": smin(8),
        "SCHAR_MAX": smax(8),
        "UCHAR_MAX": umax(8),
        "CHAR_MIN": smin(8),
        "CHAR_MAX": smax(8),
        "SHRT_MIN": smin(16),
        "SHRT_MAX": smax(16),
        "USHRT_MAX": umax(16),
        "INT_MIN": smin(32),
        "INT_MAX": smax(32),
        "UINT_MAX": umax(32),
        "LONG_MIN": smin(long_bits) + L,
        "LONG_MAX": smax(long_bits) + L,
        "ULONG_MAX": umax(long_bits) + UL,
        "LLONG_MIN": smin(64) + "LL",
        "LLONG_MAX": smax(64) + "LL",
        "ULLONG_MAX": umax(64) + "ULL",
        "SIZE_MAX": umax(long_bits) + UL,
    }


def builtin_headers(mlong: int) -> dict[str, str]:
    lim = limits(mlong)
    lim_defs = "\n".join(f"#define {k} {v}" for k, v in lim.items())
    long_bits = 64 if mlong != 32 else 32
    # stdint extremes follow the nominal widths, not the host.
    i64s = "long long" if long_bits == 64 else "long long"
    stdint = f"""
typedef signed char int8_t;
typedef short int16_t;
typedef int int32_t;
typedef long long int64_t;
typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
typedef unsigned long long uint64_t;
typedef long intptr_t;
typedef unsigned long uintptr_t;
typedef unsigned long size_t;
typedef long ptrdiff_t;
typedef long long intmax_t;
typedef unsigned long long uintmax_t;
#define INT8_MIN {lim['SCHAR_MIN']}
#define INT8_MAX {lim['SCHAR_MAX']}
#define UINT8_MAX {lim['UCHAR_MAX']}
#define INT16_MIN {lim['SHRT_MIN']}
#define INT16_MAX {lim['SHRT_MAX']}
#define UINT16_MAX {lim['USHRT_MAX']}
#define INT32_MIN {lim['INT_MIN']}
#define INT32_MAX {lim['INT_MAX']}
#define UINT32_MAX {lim['UINT_MAX']}
#define INT64_MIN {lim['LLONG_MIN']}
#define INT64_MAX {lim['LLONG_MAX']}
#define UINT64_MAX {lim['ULLONG_MAX']}
"""
    return {
        "stdio.h": """
typedef struct __cpy_file FILE;
extern FILE *stdout;
extern FILE *stderr;
int printf(const char *fmt, ...);
int fprintf(FILE *stream, const char *fmt, ...);
int sprintf(char *str, const char *fmt, ...);
int snprintf(char *str, unsigned long size, const char *fmt, ...);
int puts(const char *s);
int putchar(int c);
int getchar(void);
int fgetc(FILE *stream);
int fputc(int c, FILE *stream);
FILE *fopen(const char *path, const char *mode);
int fclose(FILE *stream);
unsigned long fread(void *ptr, unsigned long size, unsigned long nmemb, FILE *stream);
unsigned long fwrite(const void *ptr, unsigned long size, unsigned long nmemb, FILE *stream);
#define EOF (-1)
#define NULL 0
""",
        "stdlib.h": """
void *malloc(unsigned long size);
void *calloc(unsigned long nmemb, unsigned long size);
void *realloc(void *ptr, unsigned long size);
void free(void *ptr);
int atoi(const char *nptr);
int abs(int j);
long labs(long j);
void exit(int status);
void abort(void);
int rand(void);
void srand(unsigned int seed);
void qsort(void *base, unsigned long nmemb, unsigned long size, int (*compar)(const void *, const void *));
#define NULL 0
#define EXIT_SUCCESS 0
#define EXIT_FAILURE 1
""",
        "string.h": """
void *memcpy(void *dst, const void *src, unsigned long n);
void *memmove(void *dst, const void *src, unsigned long n);
void *memset(void *dst, int c, unsigned long n);
int memcmp(const void *a, const void *b, unsigned long n);
unsigned long strlen(const char *s);
int strcmp(const char *a, const char *b);
int strncmp(const char *a, const char *b, unsigned long n);
char *strcpy(char *dst, const char *src);
char *strncpy(char *dst, const char *src, unsigned long n);
char *strcat(char *dst, const char *src);
char *strchr(const char *s, int c);
char *strstr(const char *h, const char *n);
#define NULL 0
""",
        "stdint.h": stdint,
        "inttypes.h": '#include <stdint.h>\n',
        "limits.h": lim_defs + "\n",
        "stddef.h": """
typedef unsigned long size_t;
typedef long ptrdiff_t;
#define NULL 0
#define offsetof(t, m) ((size_t)&(((t *)0)->m))
""",
        "stdbool.h": """
#define true 1
#define false 0
#define bool _Bool
""",
        "ctype.h": """
int isdigit(int c);
int isspace(int c);
int isalpha(int c);
int isalnum(int c);
int isupper(int c);
int islower(int c);
int tolower(int c);
int toupper(int c);
""",
        "math.h": """
double sqrt(double x);
double sin(double x);
double cos(double x);
double tan(double x);
double asin(double x);
double acos(double x);
double atan(double x);
double atan2(double y, double x);
double sinh(double x);
double cosh(double x);
double tanh(double x);
double exp(double x);
double exp2(double x);
double log(double x);
double log10(double x);
double log2(double x);
double pow(double x, double y);
double cbrt(double x);
double hypot(double x, double y);
double floor(double x);
double ceil(double x);
double fabs(double x);
double fmod(double x, double y);
double round(double x);
double trunc(double x);
double modf(double x, double *iptr);
double frexp(double x, int *exp);
double ldexp(double x, int exp);
double fmin(double x, double y);
double fmax(double x, double y);
int isnan(double x);
int isinf(double x);
""",
        "assert.h": """
void __cpyast_assert_fail(const char *file, int line, const char *expr);
#define assert(e) ((e) ? (void)0 : __cpyast_assert_fail(__FILE__, __LINE__, #e))
""",
    }

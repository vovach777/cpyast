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
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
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
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
typedef struct __cpy_file FILE;
extern FILE *stdin;
extern FILE *stdout;
extern FILE *stderr;
int printf(const char *fmt, ...);
int fprintf(FILE *stream, const char *fmt, ...);
int sprintf(char *str, const char *fmt, ...);
int snprintf(char *str, unsigned long size, const char *fmt, ...);
int vprintf(const char *fmt, void *ap);
int vfprintf(FILE *stream, const char *fmt, void *ap);
int vsprintf(char *str, const char *fmt, void *ap);
int vsnprintf(char *str, unsigned long size, const char *fmt, void *ap);
int sscanf(const char *str, const char *fmt, ...);
int scanf(const char *fmt, ...);
int fscanf(FILE *stream, const char *fmt, ...);
char *gets(char *s);
int getc(FILE *stream);
int putc(int c, FILE *stream);
FILE *fdopen(int fd, const char *mode);
int remove(const char *path);
int puts(const char *s);
int putchar(int c);
int getchar(void);
int fgetc(FILE *stream);
int fputc(int c, FILE *stream);
char *fgets(char *s, int size, FILE *stream);
int fputs(const char *s, FILE *stream);
int ungetc(int c, FILE *stream);
FILE *fopen(const char *path, const char *mode);
int fclose(FILE *stream);
int fflush(FILE *stream);
int setvbuf(FILE *stream, char *buf, int mode, unsigned long size);
void setbuf(FILE *stream, char *buf);
void setlinebuf(FILE *stream);
int fseek(FILE *stream, long offset, int whence);
long ftell(FILE *stream);
void rewind(FILE *stream);
int feof(FILE *stream);
int ferror(FILE *stream);
void clearerr(FILE *stream);
void perror(const char *s);
unsigned long fread(void *ptr, unsigned long size, unsigned long nmemb, FILE *stream);
unsigned long fwrite(const void *ptr, unsigned long size, unsigned long nmemb, FILE *stream);
#define EOF (-1)
#define _IOFBF 0
#define _IOLBF 1
#define _IONBF 2
#define BUFSIZ 8192
#define NULL 0
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
""",
        "stdlib.h": """
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
void *malloc(unsigned long size);
void *calloc(unsigned long nmemb, unsigned long size);
void *realloc(void *ptr, unsigned long size);
void free(void *ptr);
int atoi(const char *nptr);
long atol(const char *nptr);
long long atoll(const char *nptr);
double atof(const char *nptr);
long strtol(const char *nptr, char **endptr, int base);
unsigned long strtoul(const char *nptr, char **endptr, int base);
long long strtoll(const char *nptr, char **endptr, int base);
unsigned long long strtoull(const char *nptr, char **endptr, int base);
double strtod(const char *nptr, char **endptr);
int abs(int j);
long labs(long j);
long long llabs(long long j);
void exit(int status);
void abort(void);
int rand(void);
void srand(unsigned int seed);
void qsort(void *base, unsigned long nmemb, unsigned long size, int (*compar)(const void *, const void *));
void *bsearch(const void *key, const void *base, unsigned long nmemb, unsigned long size, int (*compar)(const void *, const void *));
char *getenv(const char *name);
int system(const char *cmd);
char *realpath(const char *path, char *resolved);
long double strtold(const char *s, char **end);
float strtof(const char *s, char **end);
#define NULL 0
#define EXIT_SUCCESS 0
#define EXIT_FAILURE 1
""",
        "string.h": """
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
void *memcpy(void *dst, const void *src, unsigned long n);
void *memmove(void *dst, const void *src, unsigned long n);
void *memset(void *dst, int c, unsigned long n);
int memcmp(const void *a, const char *b, unsigned long n);
void *memchr(const void *s, int c, unsigned long n);
unsigned long strlen(const char *s);
int strcmp(const char *a, const char *b);
int strncmp(const char *a, const char *b, unsigned long n);
char *strcpy(char *dst, const char *src);
char *strncpy(char *dst, const char *src, unsigned long n);
char *strcat(char *dst, const char *src);
char *strncat(char *dst, const char *src, unsigned long n);
char *strchr(const char *s, int c);
char *strrchr(const char *s, int c);
char *strstr(const char *h, const char *n);
char *strtok(char *s, const char *delim);
char *strtok_r(char *s, const char *delim, char **saveptr);
int strcasecmp(const char *a, const char *b);
int strncasecmp(const char *a, const char *b, unsigned long n);
char *strndup(const char *s, unsigned long n);
unsigned long strcspn(const char *s, const char *reject);
unsigned long strspn(const char *s, const char *accept);
char *strpbrk(const char *s, const char *accept);
char *strdup(const char *s);
char *strerror(int errnum);
#define NULL 0
""",
        "stdint.h": stdint,
        "inttypes.h": '#include <stdint.h>\n',
        "limits.h": lim_defs + "\n",
        "stddef.h": """
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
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
int isxdigit(int c);
int ispunct(int c);
int isprint(int c);
int isgraph(int c);
int iscntrl(int c);
int isblank(int c);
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
long double ldexpl(long double x, int exp);
float ldexpf(float x, int exp);
double fmin(double x, double y);
double fmax(double x, double y);
int isnan(double x);
int isinf(double x);
""",
        "assert.h": """
void __cpyast_assert_fail(const char *file, int line, const char *expr);
#define assert(e) ((e) ? (void)0 : __cpyast_assert_fail(__FILE__, __LINE__, #e))
""",
        "sys/types.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif
""",
        "time.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif

struct tm {
    int tm_sec; int tm_min; int tm_hour; int tm_mday; int tm_mon;
    int tm_year; int tm_wday; int tm_yday; int tm_isdst;
    long tm_gmtoff; const char *tm_zone;
};
#ifndef __CPYAST_TIMESPEC
#define __CPYAST_TIMESPEC
struct timespec { time_t tv_sec; long tv_nsec; };
#endif
#define CLOCKS_PER_SEC 1000000L
#define CLOCK_REALTIME 0
#define CLOCK_MONOTONIC 1
time_t time(time_t *tloc);
clock_t clock(void);
double difftime(time_t a, time_t b);
struct tm *localtime(const time_t *t);
struct tm *gmtime(const time_t *t);
struct tm *localtime_r(const time_t *t, struct tm *res);
struct tm *gmtime_r(const time_t *t, struct tm *res);
time_t mktime(struct tm *tm);
char *asctime(const struct tm *tm);
char *ctime(const time_t *t);
size_t strftime(char *s, size_t max, const char *fmt, const struct tm *tm);
int nanosleep(const struct timespec *req, struct timespec *rem);
int clock_gettime(int clk, struct timespec *tp);
""",
        "sys/time.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif

struct timeval { time_t tv_sec; suseconds_t tv_usec; };
struct timezone { int tz_minuteswest; int tz_dsttime; };
int gettimeofday(struct timeval *tv, void *tz);
""",
        "unistd.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif

#define STDIN_FILENO 0
#define STDOUT_FILENO 1
#define STDERR_FILENO 2
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
#define F_OK 0
#define X_OK 1
#define W_OK 2
#define R_OK 4
ssize_t write(int fd, const void *buf, size_t n);
ssize_t read(int fd, void *buf, size_t n);
int usleep(useconds_t us);
unsigned int sleep(unsigned int s);
pid_t getpid(void);
pid_t getppid(void);
uid_t getuid(void);
uid_t geteuid(void);
gid_t getgid(void);
int isatty(int fd);
int close(int fd);
off_t lseek(int fd, off_t off, int whence);
int unlink(const char *path);
int access(const char *path, int mode);
char *getcwd(char *buf, size_t size);
void _exit(int code);
""",
        "fcntl.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif

#define O_RDONLY 0
#define O_WRONLY 1
#define O_RDWR 2
#define O_CREAT 0100
#define O_EXCL 0200
#define O_TRUNC 01000
#define O_APPEND 02000
#define O_NONBLOCK 04000
int open(const char *path, int flags, ...);
int creat(const char *path, mode_t mode);
""",
        "strings.h": """
#ifndef __CPYAST_POSIX_TYPES
#define __CPYAST_POSIX_TYPES
typedef long time_t;
typedef long clock_t;
typedef long ssize_t;
typedef long off_t;
typedef long suseconds_t;
typedef int pid_t;
typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
#endif
#ifndef __CPYAST_SIZE_T
#define __CPYAST_SIZE_T
typedef unsigned long size_t;
#endif
#ifndef NULL
#define NULL ((void *)0)
#endif

char *index(const char *s, int c);
char *rindex(const char *s, int c);
int strcasecmp(const char *a, const char *b);
int strncasecmp(const char *a, const char *b, size_t n);
""",
        "setjmp.h": """
typedef long jmp_buf[8];
typedef long sigjmp_buf[8];
int setjmp(jmp_buf env);
int _setjmp(jmp_buf env);
void longjmp(jmp_buf env, int val);
void _longjmp(jmp_buf env, int val);
void siglongjmp(sigjmp_buf env, int val);
#define sigsetjmp(env, save) setjmp(env)
""",
        "errno.h": """
int *__cpyast_errno_loc(void);
#define errno (*__cpyast_errno_loc())
#define EPERM 1
#define ENOENT 2
#define EIO 5
#define EBADF 9
#define ENOMEM 12
#define EACCES 13
#define EEXIST 17
#define EINVAL 22
#define EDOM 33
#define ERANGE 34
""",
        "stdarg.h": """
typedef void *va_list;
void __cpyast_va_start(va_list ap);
void __cpyast_va_end(va_list ap);
void __cpyast_va_copy(va_list dst, va_list src);
void *__cpyast_va_arg(va_list ap, void *type_tag);
#define va_start(ap, last) __cpyast_va_start(ap)
#define va_end(ap) __cpyast_va_end(ap)
#define va_copy(dst, src) __cpyast_va_copy(dst, src)
#define va_arg(ap, type) __cpyast_va_arg(ap, (type *)0)
""",
    }

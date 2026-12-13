/* otcc_py.c for cpyast: host shims without unistd (no --run) */
#define __OTCC_PY__ 1
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int *__fopen_r(unsigned char *path) { return (int *)fopen((const char *)path, "rb"); }
int __fgetc(int *f) { return fgetc((FILE *)f); }
void __fclose(int *f) { fclose((FILE *)f); }
int __out_to(unsigned char *path) { return 0; } /* no freopen in cpyast: use stdout */
int __run_bg(void) { return 0; }
int __run_go(int argc, char **argv, int first_arg, int do_exec) { return 1; }
#include "otcc_py.c"

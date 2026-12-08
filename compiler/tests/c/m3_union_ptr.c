#include <stdio.h>
#include <stdint.h>
union V { int i; char c[4]; struct { short lo, hi; } h; };
int main(void){ union V v; v.i = 0x01020304; printf("%d %d %d %zu\n", v.c[0], v.h.lo, v.h.hi, sizeof(union V)); return 0; }

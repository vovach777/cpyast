#include <stdio.h>
int g_n = 5;
static int bump(void){ g_n = 2; return 0; }
int main(void){ int i, s = 0; for (i = 0; i < g_n; i++) { s += i; if (i == 0) bump(); } printf("%d %d\n", s, i); return 0; }

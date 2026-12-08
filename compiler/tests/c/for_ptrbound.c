#include <stdio.h>
int main(void){ int i, s = 0, n = 6; int *pn = &n; for (i = 0; i < n; i++) { if (i == 1) *pn = 3; s += i; } printf("%d %d\n", s, i); return 0; }

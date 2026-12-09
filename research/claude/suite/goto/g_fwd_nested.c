#include <stdio.h>
int main(void){ int i, j, a[4][4], fi = -1, fj = -1;
  for (i = 0; i < 4; i++) for (j = 0; j < 4; j++) a[i][j] = i * 4 + j;
  for (i = 0; i < 4; i++) for (j = 0; j < 4; j++) if (a[i][j] == 9) { fi = i; fj = j; goto found; }
  printf("none\n"); return 1;
found:
  printf("%d %d %d %d\n", fi, fj, i, j); return 0; }

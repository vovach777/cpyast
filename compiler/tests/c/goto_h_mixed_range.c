#include <stdio.h>
int main(void){ int i, j, s = 0, a[8];
  for (i = 0; i < 8; i++) a[i] = i;
  j = 0;
back:
  for (i = 0; i < 8; i++) s += a[i] * (j + 1);
  j++;
  if (j < 3) goto back;
  printf("%d %d %d\n", s, i, j); return 0; }

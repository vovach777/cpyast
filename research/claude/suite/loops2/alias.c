#include <stdio.h>
int main(void){ int s = 0; int i; int k; int a[1000]; int *p = a;
  for (i = 0; i < 1000; i++) a[i] = i & 7;
  p[5] = 2000000000;
  for (k = 0; k < 2; k++) for (i = 0; i < 1000; i++) s += a[i];
  printf("%d\n", s); return 0; }

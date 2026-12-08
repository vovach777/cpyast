#include <stdio.h>
static void poke(int *q){ q[3] = 2000000000; }
int main(void){ int s = 0; int i; int a[1000];
  for (i = 0; i < 1000; i++) a[i] = i & 7;
  poke(a);
  for (i = 0; i < 1000; i++) s += a[i];
  for (i = 0; i < 1000; i++) s += a[i];
  printf("%d\n", s); return 0; }

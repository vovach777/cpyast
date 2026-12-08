#include <stdio.h>
int main(void){ int s = 0; int i; int k; int a[1000];
  for (i = 0; i < 1000; i++) a[i] = i & 7;
  for (k = 0; k < 1000; k++) for (i = 0; i < 1000; i++) s += a[i];
  printf("%d\n", s); return 0; }

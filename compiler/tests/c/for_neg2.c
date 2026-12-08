#include <stdio.h>
int main(void){ int i; int a[5]; for (i = 0; i < 5; i++) a[i] = i; int *p = a + 2; int s = 0;
  for (i = -2; i < 3; i++) s += p[i];
  printf("%d\n", s); return 0; }

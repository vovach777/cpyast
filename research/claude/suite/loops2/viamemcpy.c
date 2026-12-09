#include <stdio.h>
#include <string.h>
int main(void){ int s = 0; int i; int a[1000]; int big[2] = {2000000000, 2000000000};
  for (i = 0; i < 1000; i++) a[i] = i & 7;
  memcpy(a + 10, big, sizeof big);
  for (i = 0; i < 1000; i++) s += a[i];
  printf("%d\n", s); return 0; }

#include <stdio.h>
int main(void){ int i, s = 0, a[10];
  for (i = 0; i < 10; i++) a[i] = i;
  for (i = 0; i < 10; i++) { if (a[i] == 6) goto out; s += a[i]; }
out:
  printf("%d %d\n", s, i);
  i = 0; goto inside;
  for (i = 0; i < 10; i++) { s += 1000;
  inside: s += i; }
  printf("%d %d\n", s, i); return 0; }

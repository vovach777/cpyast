#include <stdio.h>
int main(void){ int n = 0, m = 0;
  while (1) { do { n++; if (n > 7) goto out1; } while (1); }
out1:
  for (;;) { m += n; if (m > 50) goto out2; }
out2:
  printf("%d %d\n", n, m); return 0; }

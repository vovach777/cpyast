#include <stdio.h>
int main(void){ int n = 27, steps = 0;
again:
  if (n == 1) goto done;
  n = (n & 1) ? 3 * n + 1 : n / 2; steps++;
  goto again;
done:
  printf("%d\n", steps); return 0; }

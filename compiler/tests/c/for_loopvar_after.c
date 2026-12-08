#include <stdio.h>
int main(void){ int i, n = 5, a[10]; long long t = 0;
  for (i = 0; i < n; i++) a[i] = i; printf("%d\n", i);
  for (i = 10; i > 0; i -= 3) t += i; printf("%d %lld\n", i, t);
  for (i = 0; i < 10; i += 4) { if (i == 8) break; } printf("%d\n", i);
  for (i = -3; i < 2; i++) t += i; printf("%d %lld\n", i, t);
  for (i = 0; i < 4; i++) { int i = 100; t += i; } printf("%d %lld\n", i, t);
  return 0; }

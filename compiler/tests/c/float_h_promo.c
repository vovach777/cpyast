#include <stdio.h>
int main(void){ float f = 0.1f; double d; int i = 16777217; long long L = 9007199254740993LL; unsigned u = 4000000000u;
  d = f + 0.1; printf("1 %.17g %.9g %.17g\n", d, f + 1, (double)(f * 3));
  printf("2 %.9g %.17g %.9g\n", (float)i, (double)L, (float)u);
  float g = f * f * f; double h = (double)f * f * f; printf("3 %.17g %.17g\n", (double)g, h);
  printf("4 %d %d %u\n", (int)1e9f, (int)-1e-9, (unsigned)3.99);
  char c = 65.7; short s = -3.9; printf("5 %d %d\n", c, s);
  float a[3] = {1.5f, 2.25f}; double sum = 0; int k; for (k = 0; k < 3; k++) sum += a[k]; printf("6 %g %zu\n", sum, sizeof a);
  return 0; }

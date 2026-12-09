#include <stdio.h>
int main(void){ float x = 0.1f; double y = 0.1; int n = 0; float t;
  for (t = 0; t < 1; t += 0.1f) n++;
  printf("%d %d %d %d %d\n", x == y, x == (float)y, x < y, n, 0.1f + 0.2f == 0.3f);
  float big = 16777216.0f; big = big + 1.0f; big++; printf("%.9g\n", big);
  return 0; }

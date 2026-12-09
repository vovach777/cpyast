#include <stdio.h>
int main(void){ double v[] = {0.0, -0.0, 1.0, 123456789.0, 1e-5, 0.000123456, 1e100, 2.5, 3.5, -1.25e-300};
  int i; for (i = 0; i < 10; i++) printf("%g|%e|%.3f|%10.2g|%-8.1e|%+.0f|%a\n", v[i], v[i], v[i], v[i], v[i], v[i], v[i]);
  printf("%f %5.1f %.0f %.0f %#g %#.0f\n", 1.0f/3, 2.25, 0.5, 1.5, 1.0, 2.0); return 0; }

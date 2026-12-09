#include <stdio.h>
#include <math.h>
int main(void){ double ip; int e;
  printf("%.17g %.17g %.17g %.17g\n", asin(0.5), acos(0.5), sinh(1.0), cosh(1.0));
  printf("%.17g %.17g %.17g %.17g\n", tanh(0.5), log10(1000.0), log2(8.0), exp2(0.5));
  printf("%.17g %.17g %.17g %.17g\n", cbrt(27.0), hypot(3.0, 4.0), round(-2.5), trunc(-2.7));
  { double fr = modf(-3.75, &ip); double m = frexp(48.0, &e); printf("%.17g %.17g %.17g %d %.17g\n", fr, ip, m, e, ldexp(0.75, 6)); }
  printf("%.17g %.17g %.17g %.17g\n", fmin(1.0, -2.0), fmax(1.0, -2.0), floor(2.5), atan(1.0));
  return 0; }

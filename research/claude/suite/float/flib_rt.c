#include <stdio.h>
#include <math.h>
/* volatile inputs: gcc must call libm at run time instead of folding constants with MPFR */
int main(void){ volatile double h = 0.5, one = 1.0, k = 1000.0, e8 = 8.0, c27 = 27.0, c64 = 64.0, n25 = -2.5, n27 = -2.7, n375 = -3.75, f48 = 48.0, q = 0.75, two = 2.0, x7 = 0.7;
  double ip; int e;
  printf("%.17g %.17g %.17g %.17g\n", asin(h), acos(h), sinh(one), cosh(one));
  printf("%.17g %.17g %.17g %.17g\n", tanh(h), log10(k), log2(e8), exp2(h));
  printf("%.17g %.17g %.17g %.17g\n", cbrt(c27), cbrt(c64), round(n25), trunc(n27));
  { double fr = modf(n375, &ip); double m = frexp(f48, &e); printf("%.17g %.17g %.17g %d %.17g\n", fr, ip, m, e, ldexp(q, 6)); }
  printf("%.17g %.17g %.17g %.17g %.17g\n", sin(x7), cos(x7), atan2(-one, -two), pow(two, h), exp(one));
  return 0; }

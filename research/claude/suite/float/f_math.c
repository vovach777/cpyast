#include <stdio.h>
#include <math.h>
int main(void){ double x = 0.7;
  printf("1 %.17g %.17g %.17g %.17g\n", sqrt(2.0), sin(x), cos(x), atan2(-1.0, -2.0));
  printf("2 %.17g %.17g %.17g %.17g\n", floor(-2.5), ceil(-2.5), fabs(-3.25), pow(2.0, 0.5));
  printf("3 %.17g %.17g %.17g\n", exp(1.0), log(10.0), fmod(7.5, 2.0));
  double z = 0.0; printf("4 %g %g %d\n", 1.0 / z, -1.0 / z, isnan(z / z) != 0);
  return 0; }

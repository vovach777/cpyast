#include <stdio.h>
#include <math.h>
int main(void){ double r[7]; int i;
  r[0] = sqrt(-1.0); r[1] = log(0.0); r[2] = log(-1.0); r[3] = acos(2.0); r[4] = pow(0.0, -1.0); r[5] = exp(1000.0); r[6] = fmod(1.0, 0.0);
  for (i = 0; i < 7; i++) printf("%d:%d%d%d ", i, isnan(r[i]) != 0, isinf(r[i]) != 0, r[i] > 0);
  printf("\n%g %g %g\n", log(0.0), pow(0.0, -1.0), -exp(1000.0)); return 0; }

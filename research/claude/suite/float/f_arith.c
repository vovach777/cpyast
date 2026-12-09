#include <stdio.h>
int main(void){
  float s = 0; int i; volatile float a = 5.2456017f, b = -9.957879f, c = -1.0922561f;
  for (i = 0; i < 1000000; i++) s += 0.1f;
  printf("1 %.9g\n", s);
  printf("2 %.9g %.9g\n", a * b + c, (double)a * b + c);
  float x = 16777216.0f; x += 1; printf("3 %.9g\n", x);
  printf("4 %d %d\n", 0.1f == 0.1, (float)0.1 == 0.1f);
  float h = 1.0f / 3.0f; double hd = 1.0 / 3.0; printf("5 %.9g %.17g %.17g\n", h, (double)h, hd);
  printf("6 %d %d %d %d\n", (int)-2.7f, (int)2.7, (int)-0.5, (unsigned char)(int)300.9f);
  int big = 16777217; float fb = big; printf("7 %.9g %d\n", fb, (int)fb);
  printf("8 %.9g %.9g\n", s + 1, s + 0.1);
  printf("9 %f %e %g %g %g\n", 3.14159265, 12345.678, 0.0001, 1e20, 100000.0);
  printf("10 %.3f %10.4f|%-10.2e|%+g\n", 2.0f / 3, -1.5, 6.02e23, 0.5);
  return 0; }

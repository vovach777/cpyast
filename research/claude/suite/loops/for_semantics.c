#include <stdio.h>
int main(int argc, char **argv){
  int i, j, s = 0, n = 10, a[20];
  for (i = 0; i < 20; i++) a[i] = i * 3;
  for (i = 0; i < n; i++) s += a[i];
  printf("1 %d %d\n", s, i);
  for (i = 5; i < 3; i++) s = -1;
  printf("2 %d %d\n", s, i);
  for (i = 0; i < 10; i++) { if (i == 4) i += 2; s += i; }
  printf("3 %d %d\n", s, i);
  for (i = 0; i < n; i++) { if (i == 3) n = 6; s += i; }
  printf("4 %d %d %d\n", s, i, n);
  for (i = 0; i < 10; i++) { if (i == 7) break; if (i & 1) continue; s += i; }
  printf("5 %d %d\n", s, i);
  for (i = 9; i >= 0; i--) s += a[i];
  printf("6 %d %d\n", s, i);
  for (i = 0; i <= 10; i += 3) s += i;
  printf("7 %d %d\n", s, i);
  for (i = 0; i < 3; i++) for (j = i; j < 3; j++) s += i * j;
  printf("8 %d %d %d\n", s, i, j);
  int *p = &i; for (i = 0; i < 5; i++) { if (i == 1) *p = 3; s += i; }
  printf("9 %d %d\n", s, i);
  unsigned u; for (u = 0; u < 5u; u++) s += u;
  printf("10 %d %u\n", s, u);
  long long big = 0; for (i = argc - 1; i < 100000; i++) big += i;
  printf("11 %lld\n", big);
  int m = 4; for (i = 0; i < m * 2; i++) { s += i; } printf("12 %d %d\n", s, i);
  for (i = 0; i < 3; i++) { int i2 = i; s += i2; } printf("13 %d\n", s);
  return 0; }

#include <stdio.h>
int main(int argc, char **argv){ int s = 0; int i; int a[1000];
  for (i = 0; i < 1000; i++) a[i] = i & 7;
  a[argc] = 2147483000;
  for (i = 0; i < 1000; i++) s += a[i];
  printf("%d\n", s); return 0; }

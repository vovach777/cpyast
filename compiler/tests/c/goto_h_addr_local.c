#include <stdio.h>
static void inc(int *p){ (*p)++; }
int main(void){ int x = 0, k = 0, a[4];
top:
  inc(&x); a[k] = x * 10; k++;
  if (k < 4) goto top;
  printf("%d %d %d\n", x, a[0], a[3]); return 0; }

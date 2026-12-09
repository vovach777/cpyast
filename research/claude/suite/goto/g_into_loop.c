#include <stdio.h>
int main(void){ int i = 0, s = 0;
  goto mid;
  while (i < 5) {
    s += 100;
  mid:
    s += i; i++;
  }
  printf("%d %d\n", s, i); return 0; }

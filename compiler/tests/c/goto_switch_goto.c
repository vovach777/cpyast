#include <stdio.h>
int main(void){ int i, s = 0;
  for (i = 0; i < 6; i++) {
    switch (i) { case 1: goto skip; case 4: s += 40; break; default: s += i; }
    s += 1000;
  skip: ;
  }
  printf("%d\n", s); return 0; }

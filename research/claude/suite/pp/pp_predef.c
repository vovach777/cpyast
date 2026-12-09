#include <stdio.h>
int main(void){ int u = 0, l = 0, x = 0, s = 0;
#ifdef unix
  u += 1;
#endif
#ifdef __unix__
  u += 10;
#endif
#if defined(linux) && defined(__linux__)
  l = 1;
#endif
#ifdef __x86_64__
  x = 1;
#endif
#if __STDC__ == 1
  s = 1;
#endif
  printf("%d %d %d %d %d\n", u, l, x, s, unix + __unix__);
  return 0; }

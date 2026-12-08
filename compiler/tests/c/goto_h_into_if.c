#include <stdio.h>
int main(int argc, char **argv){ int s = 1;
  if (argc > 5) goto never;
  goto in;
  if (argc > 100) { s = 100; in: s += 5; } else { s = -1; }
  printf("%d\n", s);
never:
  return 0; }

#include <stdio.h>
static int f(int n){ int acc = 0;
top:
  if (n <= 0) goto end;
  acc += n; if (n == 3) { acc += f(n - 2); }
  n--; goto top;
end:
  return acc; }
int main(void){ printf("%d %d\n", f(5), f(0)); return 0; }

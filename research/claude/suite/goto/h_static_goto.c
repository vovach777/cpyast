#include <stdio.h>
static int f(void){ static int calls; int r = 0; calls++;
  if (calls & 1) goto odd;
  r = 2; goto end;
odd: r = 1;
end: return r * 10 + calls; }
int main(void){ int a = f(); int b = f(); int c = f(); printf("%d %d %d\n", a, b, c); return 0; }

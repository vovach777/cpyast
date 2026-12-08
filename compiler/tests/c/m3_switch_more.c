#include <stdio.h>
enum op { ADD, SUB, MUL };
static int ev(enum op o, int a, int b){ switch (o) { case ADD: return a + b; case SUB: return a - b; default: break; } return a * b; }
int main(void){ int i, n = 0; const char *s = "a1-b2"; for (i = 0; s[i]; i++) { switch (s[i]) { case 'a': case 'b': n += 10; break; case '-': n = -n; break; default: if (s[i] >= '0' && s[i] <= '9') n += s[i] - '0'; } }
 int k = 0; switch (n) { } switch (3) { default: k = 1; case 1: k += 2; }
 printf("%d %d %d %d %d\n", n, ev(ADD, 2, 3), ev(SUB, 2, 3), ev(MUL, 2, 3), k); return 0; }

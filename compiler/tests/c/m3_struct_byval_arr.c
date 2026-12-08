#include <stdio.h>
struct s { int a[3]; };
static void f(struct s v){ v.a[0] = 99; }
static struct s g(struct s v){ v.a[1] = 7; return v; }
int main(void){ struct s x = {{1, 2, 3}}; struct s y; f(x); y = g(x); printf("%d %d %d %d\n", x.a[0], x.a[1], y.a[1], y.a[0]); return 0; }

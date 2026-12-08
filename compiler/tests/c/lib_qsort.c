#include <stdio.h>
#include <stdlib.h>
static int cmp(const void *a, const void *b){ return *(const int *)a - *(const int *)b; }
struct ops { int (*f)(int, int); const char *n; };
static int add(int a, int b){ return a + b; } static int mul(int a, int b){ return a * b; }
static int (*pick(int k))(int, int){ return k ? mul : add; }
int main(void){ int v[5] = {5, 1, 4, 2, 3}; qsort(v, 5, sizeof v[0], cmp); struct ops t[] = {{add, "add"}, {mul, "mul"}};
 printf("%d%d%d%d%d %s=%d %d %d\n", v[0], v[1], v[2], v[3], v[4], t[1].n, t[1].f(3, 4), pick(0)(2, 3), pick(0) == add); return 0; }

#include <stdio.h>
static int sq(int x){ return x * x; } static int neg(int x){ return -x; }
typedef int (*op_t)(int);
static int ap(int (*f)(int), int v){ return f(v); }
int main(void){ op_t t[2] = {sq, neg}; int (*p)(int) = neg; struct { op_t f; } s = {sq};
 printf("%d %d %d %d %d\n", ap(sq, 7), t[1](3), p(4), (*p)(5), s.f(6)); return 0; }

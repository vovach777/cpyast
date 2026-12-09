#include <stdio.h>
static int sq(int x){return x*x;} int ap(int (*f)(int), int v){ return f(v); }
int main(void){ int (*t[1])(int) = {sq}; printf("%d %d\n", ap(sq,7), t[0](3)); return 0; }
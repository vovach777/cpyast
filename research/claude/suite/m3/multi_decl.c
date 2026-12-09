#include <stdio.h>
int a, b = 2, *pp, c[3];
int main(void){ int x = 1, y, *q = &x; y = x + b; pp = &b; c[1] = 4; printf("%d %d %d %d %d\n", y, *pp, *q, c[1], a); return 0; }

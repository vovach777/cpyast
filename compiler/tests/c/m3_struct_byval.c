#include <stdio.h>
typedef struct { int x, y; char tag[4]; } P;
static P mk(int x, int y){ P p; p.x = x; p.y = y; p.tag[0] = 'a'; p.tag[1] = 0; return p; }
static int sum(P p){ p.x += 100; return p.x + p.y; }
int main(void){ P a = mk(1, 2); P b = a; b.tag[0] = 'b'; int s = sum(a);
 printf("%d %d %d %s %s\n", s, a.x, b.x, a.tag, b.tag); return 0; }

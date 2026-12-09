#include <stdio.h>
struct in { int a; int b[3]; }; struct out { struct in i; struct in *p; int n; };
int main(void){ struct out o; struct in x; x.a = 5; x.b[2] = 9; o.i = x; o.p = &o.i; o.p->b[1] = 4; o.n = o.i.b[2] + o.p->a;
 struct out arr[2]; arr[1] = o; arr[1].i.a = 77; printf("%d %d %d %d %d\n", o.i.b[1], o.n, arr[1].p->a, arr[1].i.a, o.i.a); return 0; }

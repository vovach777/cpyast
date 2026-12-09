#include <stdio.h>
#include <stdlib.h>
struct e { short k; int v; };
int main(void){ struct e *a = malloc(4 * sizeof *a); int i; for (i = 0; i < 4; i++) { a[i].k = i; a[i].v = i * 10; }
 struct e *p = a + 1; p++; struct e *end = a + 4; int s = 0; while (p < end) { s += p->v; p++; }
 printf("%d %d %d\n", s, (int)(end - a), (a + 3)->k); free(a); return 0; }

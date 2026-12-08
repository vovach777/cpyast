#include <stdio.h>
#include <stdlib.h>
typedef struct { int x, y; } pt;
struct node { int v; struct node *next; };
static int len(struct node *n){ int k = 0; for (; n; n = n->next) k++; return k; }
int main(void){ pt a = {3, 4}; pt b; b = a; b.x += 10; pt *q = &b; q->y *= 2;
 struct node *h = 0; int i; for (i = 0; i < 5; i++) { struct node *n = malloc(sizeof *n); n->v = i; n->next = h; h = n; }
 printf("%d %d %d %d %d %d\n", a.x, a.y, b.x, b.y, len(h), h->next->v);
 while (h) { struct node *t = h->next; free(h); h = t; }
 printf("%zu %zu\n", sizeof(pt), sizeof(struct node)); return 0; }

#include <stdio.h>
typedef struct pt { int x, y; } pt; struct node { int v; struct node *next; };
int main(void){ pt a = {3,4}; pt *q=&a; q->y+=10; struct node n2={2,0}, n1={1,&n2}; printf("%d %d %d\n", a.x, a.y, n1.next->v); return 0; }
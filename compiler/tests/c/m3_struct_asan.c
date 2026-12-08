#include <stdlib.h>
struct e { int v[2]; };
int main(void){ struct e *a = malloc(sizeof(struct e)); a[1].v[0] = 1; free(a); return 0; }

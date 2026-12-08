#include <stdio.h>
#include <stddef.h>
struct A { char c; int i; char d; }; struct B { char c; long long l; short s; }; struct C { char a[3]; };
struct N { struct A a; struct C c[2]; int k; };
int main(void){ printf("%zu %zu %zu %zu\n", sizeof(struct A), sizeof(struct B), sizeof(struct C), sizeof(struct N)); return 0; }

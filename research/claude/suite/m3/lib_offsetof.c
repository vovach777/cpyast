#include <stdio.h>
#include <stddef.h>
struct A { char c; int i; char d; }; struct B { char c; long long l; short s; };
int main(void){ printf("%zu %zu %zu\n", offsetof(struct A, d), offsetof(struct B, l), offsetof(struct B, s)); return 0; }

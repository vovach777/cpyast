#include <stdio.h>
int main(void){ int n = 0, k = 5; do { n += k; } while (--k); do n++; while (0); printf("%d\n", n); return 0; }

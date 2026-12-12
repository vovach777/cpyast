/* Test HEAP growth (malloc inside loop body) while a typed view is hoisted. */
#include <stdio.h>
#include <stdlib.h>

static int *alloc_chunk(int n) {
    int *p = (int *)malloc((size_t)n * sizeof(int));
    if (!p) return 0;
    p[0] = n;
    p[n - 1] = n * 3;
    return p;
}

int main(void) {
    int n = 64;
    int *a = (int *)malloc((size_t)n * sizeof(int));
    int *chunks[64];
    int i;
    long long acc = 0;

    if (!a) return 1;
    for (i = 0; i < n; i++) {
        a[i] = (i * 13) - 200;
    }

    /* Loop with hoisted view over `a` while repeatedly growing HEAP via malloc */
    for (i = 0; i < n; i++) {
        int before = a[i];
        int *c = (int *)malloc(16384 * sizeof(int));
        int *d = alloc_chunk(1024);
        if (!c || !d) return 2;
        c[0] = before + 1;
        c[16383] = before - 1;
        a[i] = before + (c[0] - c[16383]) + (d[0] - 1024) + (d[1023] - 3072);
        chunks[i] = c;
        free(d);
    }

    for (i = 0; i < n; i++) {
        acc += a[i];
        free(chunks[i]);
    }
    free(a);

    printf("acc=%lld\n", acc);
    return 0;
}

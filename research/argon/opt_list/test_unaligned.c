/* Test unaligned int*, short*, and double* reads and writes in loops. */
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    char *raw = (char *)malloc(512);
    int i;
    long long sum_i = 0;
    long long sum_s = 0;
    double sum_d = 0.0;

    if (!raw) return 1;
    for (i = 0; i < 512; i++) raw[i] = 0;

    /* Unaligned int* at +1, +2, +3 */
    {
        int *p1 = (int *)(raw + 1);
        int *p2 = (int *)(raw + 66);
        int *p3 = (int *)(raw + 131);
        for (i = 0; i < 12; i++) {
            p1[i] = (i & 1) ? -(i * 100003 + 7) : (i * 100003 + 7);
            p2[i] = (i * 17) - 500;
            p3[i] = 0x10000000 + i * 97;
        }
        for (i = 0; i < 12; i++) {
            sum_i += p1[i] + p2[i] + p3[i];
        }
    }

    /* Unaligned short* at +1 */
    {
        short *sp = (short *)(raw + 201);
        for (i = 0; i < 20; i++) {
            sp[i] = (short)((i & 1) ? -(i * 31 + 3) : (i * 31 + 3));
        }
        for (i = 0; i < 20; i++) {
            sum_s += sp[i];
        }
    }

    /* Unaligned double* at +3 and +5 */
    {
        double *d1 = (double *)(raw + 259);
        double *d2 = (double *)(raw + 365);
        for (i = 0; i < 10; i++) {
            d1[i] = (double)i * 1.25 - 3.5;
            d2[i] = (double)(i + 1) * 0.5;
        }
        for (i = 0; i < 10; i++) {
            sum_d += d1[i] * d2[i];
        }
    }

    printf("sum_i=%lld sum_s=%lld sum_d=%.6f\n", sum_i, sum_s, sum_d);
    free(raw);
    return 0;
}

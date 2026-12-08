
#include <stdio.h>
#include <stdlib.h>
int main() {
    unsigned char *p = malloc(8);
    int i = 0;
    while (i < 8) { p[i] = i; i++; }
    i = -1;
    printf("%d\n", p[i]);
    free(p);
    return 0;
}

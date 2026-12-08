
#include <stdio.h>
#include <stdlib.h>
int main() {
    int *buf = malloc(8 * 4);
    int i = 0;
    while (i < 8) { buf[i] = i * 10; i++; }
    int *p = buf + 4;
    p[-1] = 777;
    printf("%d %d\n", p[-1], buf[3]);
    free(buf);
    return 0;
}

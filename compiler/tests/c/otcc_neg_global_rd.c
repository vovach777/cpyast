
#include <stdio.h>
int g[8];
int main() {
    int i = 0;
    while (i < 8) { g[i] = i; i++; }
    i = -1;
    printf("%d\n", g[i]);
    return 0;
}

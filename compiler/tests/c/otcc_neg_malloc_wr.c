
#include <stdlib.h>
int main() {
    unsigned char *p = malloc(8);
    int i = -1;
    p[i] = 42;
    free(p);
    return 0;
}

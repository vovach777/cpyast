#include <stdio.h>
int main(void) {
    unsigned int u = 0;
    u--;
    printf("%u\n", u);
    printf("%u\n", 0xFFFFFFFFu + 1u);
    return 0;
}

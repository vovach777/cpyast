
#include <stdio.h>
int main() {
    int a[8];
    int i = 0;
    while (i < 8) { a[i] = i; i++; }
    i = -1;
    printf("%d\n", a[i]);
    return 0;
}

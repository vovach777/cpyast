#include <stdio.h>
int a, b = 2, *pp, arr[3] = {1,2,3};
int main(void){ int x = 1, y, z = 3; y = x + z; pp = &b; printf("%d %d %d %d\n", y, *pp, arr[2], a); return 0; }

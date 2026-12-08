#include <stdio.h>
int main(void){ int a[6] = {[2] = 7, [4] = 9}; printf("%d %d %d\n", a[0], a[2], a[4]); return 0; }

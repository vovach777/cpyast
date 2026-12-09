#include <stdio.h>
int main(void){ int a[4]; int *p = a + 2; p[-1] = 5; printf("%d\n", a[1]); p -= 3; printf("x\n"); *p = 1; return 0; }

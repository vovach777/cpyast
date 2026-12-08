#include <stdio.h>
#include <stdlib.h>
int main(void){ int a[4]; int *p; a[0]=0; a[1]=0; a[2]=0; a[3]=0; p = a; p -= 1; *p = 7; printf("%d %d\n", a[3], a[0]);
 int *m = malloc(4*sizeof(int)); m[0]=0; m[3]=0; int *q = m - 1; *q = 9; printf("%d\n", m[3]); free(m); return 0; }

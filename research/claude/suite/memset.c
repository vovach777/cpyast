#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void){ unsigned char *m=malloc(16); memset(m,0xAB,16); memcpy(m+4,"xyz",3); printf("%d %c\n", m[0], m[5]); free(m); return 0; }
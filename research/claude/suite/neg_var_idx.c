#include <stdio.h>
int main(int argc, char **argv){ int a[4]; int i = argc - 2; a[0]=1; a[1]=2; a[2]=3; a[3]=4; printf("%d\n", a[i]); a[i] = 99; printf("%d\n", a[3]); return 0; }

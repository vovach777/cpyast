#include <stdio.h>
int main(int argc, char **argv){ int s = 0; int i; int a[4]; for(i=0;i<4;i++) a[i]=i*1000000000; for(i=0;i<4;i++) s += a[i]; printf("%d\n", s); return 0; }

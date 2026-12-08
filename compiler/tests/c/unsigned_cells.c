#include <stdio.h>
int main(void){ unsigned short a[2]; a[0]=65535; a[0]++; a[1]=a[0]-1; printf("%d %d\n",a[0],a[1]);
 unsigned short s = 65535; s += 2; printf("%d\n", s);
 unsigned u = 1; int i; for(i=0;i<40;i++) u = u*3; printf("%u\n", u);
 unsigned char buf[4]; unsigned char *p = buf; *p = 250; *p += 10; printf("%d\n", buf[0]);
 return 0; }

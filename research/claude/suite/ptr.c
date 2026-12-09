#include <stdio.h>
int main(void){ const char *s="abc"; int n=0; while(*s){ n+=*s; s++; } printf("%d\n",n);
 char buf[8]; char *p=buf; *p++='x'; *p++='y'; *p=0; printf("%s %d\n",buf,(int)(p-buf));
 const char *q="hi"; printf("%c\n", *q++); printf("%c\n", *q); return 0; }

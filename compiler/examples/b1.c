#include <stdio.h>
int main(void){
  const char *s = "abc"; int n = 0; while (*s) { n += *s; s++; } printf("%d\n", n);
  char buf[8]; char *p = buf; *p++ = 'x'; *p++ = 'y'; *p = 0; printf("%s %d\n", buf, (int)(p - buf));
  const char *q = "hi"; printf("%c\n", *q++); printf("%c\n", *q);
  int a[4]; a[0]=0; a[1]=0; a[2]=0; a[3]=0; int *r = a; r += 2; *r = 7; r -= 1; printf("%d\n", a[2] + (int)(r - a));
  return 0;
}

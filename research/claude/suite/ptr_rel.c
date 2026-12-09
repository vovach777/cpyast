#include <stdio.h>
int main(void){
  int a[4];
  int *p = a;
  int *e = a + 4;
  int *m = a + 2;
  printf("%d %d %d %d %d %d\n", p < e, p <= p, e > p, e >= e, m < p, m >= e);
  return 0;
}

#include <stdio.h>
#define F(a, b) ((a) * 10 + (b))
#define LN __LINE__
#define ID(x) x
#define CALL ID
int main(void){ int r, l1, l2;
  r = F(1, /* a ) comment ( */
        2);
  printf("%d ", r);
  r = F(sizeof(")("), 3);
  printf("%d ", r);
  l1 = ID(
    __LINE__);
  l2 = LN;
  printf("%d %d ", l1, l2);
  r = CALL
  (7);
  printf("%d ", r);
  r = ID
  /* comment between name and paren */
  (8);
  printf("%d\n", r);
  return 0; }

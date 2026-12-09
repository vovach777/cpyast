#include <stdlib.h>
int main(void){ int *p = malloc(4 * sizeof(int)); int i = 0;
again:
  p[i] = i; i++;
  if (i < 6) goto again;
  free(p); return 0; }

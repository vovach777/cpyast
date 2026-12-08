#include <stdio.h>
#include <stdlib.h>
static int work(int fail_at){ int rc = -1; char *a = 0, *b = 0, *c = 0;
  a = malloc(8); if (!a || fail_at == 1) goto out;
  b = malloc(8); if (!b || fail_at == 2) goto free_a;
  c = malloc(8); if (!c || fail_at == 3) goto free_b;
  rc = fail_at * 10; free(c);
free_b: free(b);
free_a: free(a);
out: return rc; }
int main(void){ printf("%d %d %d %d\n", work(0), work(1), work(2), work(3)); return 0; }

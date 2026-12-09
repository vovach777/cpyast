#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int sum(const int *p, int n){ int s = 0; while (n--) s += *p++; return s; }
int main(void){
  int a[6]; { int k; for (k = 0; k < 6; k++) a[k] = k + 1; }
  int *p = a + 2; p -= 2;
  printf("1 %d %d %d\n", p == a, p != a, (int)(p - a));
  int *e = a + 6; int *q = a; int c = 0; while (q < e) { c += *q; q++; } printf("2 %d %d\n", c, q == e);
  printf("3 %d %d\n", sum(a + 1, 3), sum(p, 6));
  char *s = malloc(16); strcpy(s, "hello"); char *t = s + 1; t--; printf("4 %d %s %zu\n", t == s, t, strlen(t + 2));
  free(t);
  int *n = 0; printf("5 %d %d\n", n == 0, !n);
  int *r = a + 3; printf("6 %d %d %d\n", r[-1], r[-3], *(r - 2));
  char buf[8]; memcpy(buf, "abcdefg", 8); char *u = buf + 4; memmove(u - 2, u, 3); printf("7 %s\n", buf);
  int **pp = malloc(2 * sizeof(int *)); pp[0] = a + 1; pp[1] = a; printf("8 %d %d %d\n", *pp[0], pp[1][5], pp[0] - pp[1]);
  free(pp);
  return 0;
}

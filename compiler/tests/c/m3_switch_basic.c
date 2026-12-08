#include <stdio.h>
static const char *nm(int k){ switch (k) { case 0: return "zero"; case 1: case 2: return "small"; default: return "big"; } }
int main(void){ int s = 0, i; for (i = 0; i < 6; i++) switch (i) { case 0: s += 1; case 1: s += 10; break; case 3: continue; default: s += 100; }
 printf("%d %s %s %s\n", s, nm(0), nm(2), nm(9)); return 0; }

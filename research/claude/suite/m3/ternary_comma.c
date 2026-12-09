#include <stdio.h>
int main(void){ int i, j, s = 0; for (i = 0, j = 10; i < j; i++, j--) s += i < 3 ? i : j; printf("%d\n", s); return 0; }

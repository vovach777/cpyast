#include <stdio.h>
int a[1000];
static void init(void){ int i; for (i = 0; i < 1000; i++) a[i] = i & 7; }
static void spoil(void){ a[7] = 2147483000; }
int main(void){ int s = 0; int i; init(); spoil(); for (i = 0; i < 1000; i++) s += a[i]; printf("%d\n", s); return 0; }

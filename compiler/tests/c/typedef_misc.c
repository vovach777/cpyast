#include <stdio.h>
typedef unsigned int u32; typedef u32 *pu32; typedef char line[16];
int main(void){ u32 v = 7; pu32 p = &v; line l; l[0] = 'z'; l[1] = 0; *p += 1; printf("%u %s %zu\n", v, l, sizeof(line)); return 0; }

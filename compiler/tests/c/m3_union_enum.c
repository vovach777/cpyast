#include <stdio.h>
#include <stdint.h>
enum color { RED, GREEN = 5, BLUE };
union u32b { uint32_t u; unsigned char b[4]; };
int main(void){ enum color c = BLUE; union u32b x; x.u = 0x11223344u;
 printf("%d %d %x %x %zu\n", c, GREEN, x.b[0], x.b[3], sizeof x); return 0; }

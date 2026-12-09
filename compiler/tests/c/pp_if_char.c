#include <stdio.h>
#if 'A' == 65
#define A1 1
#else
#define A1 0
#endif
#if (1 ? 2 : 3) == 2
#define A2 1
#else
#define A2 0
#endif
#if UNDEFINED_ID == 0 && (-1 < 0) && (0x10 >> 2) == 4 && '\n' == 10
#define A3 1
#else
#define A3 0
#endif
int main(void){ printf("%d %d %d\n", A1, A2, A3); return 0; }

#include <stdio.h>
#include <stdint.h>
int main(void){ uint64_t x=0x9E3779B97F4A7C15ull; for(int i=0;i<3;i++) x = x*x + 1; printf("%llu\n",(unsigned long long)x); return 0; }
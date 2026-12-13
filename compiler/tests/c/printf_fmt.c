#include <stdio.h>
#include <stdint.h>
int main(void)
{
	int8_t c8 = -5; int16_t s16 = -1234; uint32_t u = 4000000000u; int64_t l = -1234567890123L;
	uint8_t b = 9;
	printf("[%02x][%2x][%-4x|][%04X][%#x][%#o][%o]\n", b, b, b, 255, 255, 8, 8);
	printf("[%d][%5d][%-5d|][%05d][%+d][% d][%.3d]\n", 42, 42, 42, -42, 42, 42, 7);
	printf("[%u][%x][%hhd][%hd][%ld][%lu]\n", u, u, c8, s16, l, (unsigned long)l);
	printf("[%c][%3c][%-3c|][%s][%.2s][%6s][%-6s|]\n", 'A', 'B', 'C', "hello", "hello", "ab", "ab");
	printf("[%f][%.2f][%8.3f][%e][%.3e][%g][%g][%G]\n", 3.14159, 3.14159, -2.5, 12345.678, 0.000123, 0.0001, 1e20, 1e-10);
	printf("[%*d][%-*d|][%.*f]\n", 6, 7, 6, 7, 2, 1.23456);
	printf("[%lld][%llu][%llx][%20lld][%jd]\n", (long long)l * 1000, (unsigned long long)-1, (unsigned long long)l, -9223372036854775807LL - 1, (intmax_t)l);
	printf("[%%][%5.1f%%]\n", 99.5);
	return 0;
}

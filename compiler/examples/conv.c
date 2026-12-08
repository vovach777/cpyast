#include <stdio.h>
#include <stdint.h>
int main(void){
  unsigned u = 0; u--;
  printf("1 %u\n", u);
  printf("2 %u\n", 0xFFFFFFFFu + 1u);
  unsigned char c = 200; c += 100; printf("3 %d\n", c);
  printf("4 %d\n", (unsigned short)-1);
  printf("5 %d\n", -1 < 0u);
  unsigned x = 3; printf("6 %d\n", x - 5 > 0);
  printf("7 %d\n", (int)3000000000u);
  printf("8 %llu\n", ~0ull);
  printf("9 %u\n", 1u << 31);
  printf("10 %u\n", (0u - 2) >> 1);
  printf("11 %u\n", (0u - 1) / 3);
  int a = 2000000000; printf("12 %lld\n", (long long)a * a);
  uint32_t h = 2166136261u; const char *s = "abc";
  while (*s) { h ^= (unsigned char)*s++; h *= 16777619u; }
  printf("13 %08x\n", h);
  printf("14 %d %d\n", -7 / 2, -7 % 2);
  printf("15 %d\n", -8 >> 1);
  uint8_t b = 255; b++; printf("16 %d\n", b);
  int64_t m = INT64_MIN; printf("17 %lld\n", (long long)(uint64_t)m);
  return 0;
}

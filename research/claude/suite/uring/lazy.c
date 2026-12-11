/* Unsigned laziness: every place where a u32 value with pending wrap ("debt") is observed.
   Each line must equal gcc. No UB: all arithmetic is unsigned int / unsigned long long. */
#include <stdio.h>
typedef unsigned long long u64;
struct S { unsigned char c; unsigned short h; unsigned u; u64 q; };
static u64 widen(u64 v) { return v; }
static u64 ret_widen(unsigned a, unsigned b) { return a * b; }
static double to_d(unsigned a, unsigned b) { return a * b; }
int main(void) {
  volatile unsigned a = 4000000000u, b = 5u, c = 0u, d = 3000000000u;
  volatile u64 x = 0xFFFFFFFFFFFFFFFFull, y = 0x9E3779B97F4A7C15ull;
  unsigned char ac[4]; unsigned short ah[4]; unsigned au[4]; u64 aq[4]; struct S s;
  unsigned h32 = 2166136261u; u64 h64 = 1469598103934665603ull; int i;
  /* widening u32 -> u64 is an observation point */
  printf("w1 %llu\n", (u64)(a * b));
  printf("w2 %llu\n", (u64)(c ? a : a * b));
  { u64 w = c ? a : a * b; printf("w3 %llu\n", w); }
  { u64 w = a * b; printf("w4 %llu\n", w); }
  printf("w5 %llu\n", widen(a * b));
  printf("w6 %llu\n", ret_widen(a, b));
  { u64 w = 7; w += a * b; printf("w7 %llu\n", w); }
  printf("w8 %llu\n", (u64)(c, a * b));
  printf("w9 %llu %llu\n", (u64)~(a * b), (u64)-(a * b));
  printf("w10 %llu\n", (u64)(unsigned)(a * b) * 3u);
  /* to signed and to floating point */
  printf("s1 %d\n", (int)(a * b));
  { long long t = a * b; printf("s2 %lld\n", t); }
  printf("f1 %.1f %.1f\n", to_d(a, b), (double)(a * d));
  /* compare, switch, index */
  printf("c1 %d %d %d\n", a * b < 5u, a * b == d * d, a * b > a);
  switch (a * b) { case 2820130816u: printf("sw ok\n"); break; default: printf("sw bad\n"); }
  au[0] = 10; au[1] = 11; au[2] = 12; au[3] = 13;
  printf("i1 %u %u\n", au[(a * b) % 4u], au[(unsigned char)(a * b) & 3u]);
  /* stores into narrower memory */
  ac[0] = a * b; ah[0] = a * b; au[0] = a * b; aq[0] = a * b;
  s.c = a * d; s.h = a * d; s.u = a * d; s.q = a * d;
  printf("m1 %u %u %u %llu\n", ac[0], ah[0], au[0], aq[0]);
  printf("m2 %u %u %u %llu\n", s.c, s.h, s.u, s.q);
  /* shifts, division after debt */
  printf("r1 %u %u %u\n", (a * b) >> 3, (a * b) << 3 >> 3, (a * b) / 7u);
  printf("r2 %x %u\n", a * d, (a * d) % 1000u);
  /* bit ops with constants wider than the target */
  printf("k1 %u\n", (unsigned)(unsigned char)((65535u * 65535u) & ((unsigned)x >> b)));
  printf("k2 %u\n", 3u % ((unsigned)(u64)9223372036854775808ull | 1u));
  printf("k3 %u %u\n", (unsigned char)(4294836225u & a), (unsigned short)(0xFFFF0001u & d));
  /* u64 chains and loop-carried values */
  printf("q1 %llu\n", x * x * x * x + y);
  printf("q2 %llu\n", (y * y) >> 7);
  for (i = 0; i < 1000; i++) { h32 = (h32 ^ (unsigned)i) * 16777619u; h64 = (h64 ^ (u64)i) * 1099511628211ull; }
  printf("h %u %llu\n", h32, h64);
  return 0;
}

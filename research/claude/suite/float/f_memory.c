#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include <stdlib.h>
struct P { char c; float f; double d; float g[3]; };
union U { float f; uint32_t u; unsigned char b[4]; };
static float rsqrt(float n){ union U y; y.f = n; y.u = 0x5f3759df - (y.u >> 1); y.f = y.f * (1.5f - 0.5f * n * y.f * y.f); return y.f; }
int main(void){ union U v; v.f = 1.0f / 3.0f; uint32_t m; float back;
  memcpy(&m, &v.f, 4); m ^= 0x80000000u; memcpy(&back, &m, 4);
  printf("1 %08x %08x %.9g %d\n", v.u, m, back, v.b[3]);
  printf("2 %zu %zu %zu %zu\n", sizeof(float), sizeof(double), sizeof(struct P), sizeof(union U));
  float *arr = malloc(4 * sizeof *arr); int i; for (i = 0; i < 4; i++) arr[i] = i * 0.1f;
  double acc = 0; for (i = 0; i < 4; i++) acc += arr[i];
  printf("3 %.17g %.9g\n", acc, arr[3]); free(arr);
  struct P p; p.f = 0.1; p.d = p.f; p.g[2] = p.d * 3; printf("4 %.17g %.9g\n", p.d, p.g[2]);
  printf("5 %.9g %.9g\n", rsqrt(4.0f), rsqrt(2.0f));
  return 0; }

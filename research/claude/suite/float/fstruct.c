#include <stdio.h>
#include <string.h>
#include <stdlib.h>
typedef struct { float x, y; double w; } V;
static V add(V a, V b){ V r; r.x = a.x + b.x; r.y = a.y + b.y; r.w = a.w * b.w; return r; }
static float dot(const float *p, const float *q, int n){ float s = 0; int i; for (i = 0; i < n; i++) s += p[i] * q[i]; return s; }
int main(void){ V a = {0.1f, 0.2f, 1.5}, b = {0.7f, 0.3f, 2.0}; V c = add(a, b);
  float *buf = malloc(8 * sizeof(float)); int i; for (i = 0; i < 8; i++) buf[i] = 1.0f / (i + 1);
  unsigned char raw[8]; memcpy(raw, &c.w, 8);
  printf("%.9g %.9g %.17g %zu %.9g %02x%02x\n", c.x, c.y, c.w, sizeof(V), dot(buf, buf, 8), raw[7], raw[6]);
  free(buf); return 0; }

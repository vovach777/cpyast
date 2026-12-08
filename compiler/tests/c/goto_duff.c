#include <stdio.h>
static void copy(char *to, const char *from, int count){ int n = (count + 7) / 8;
  switch (count % 8) { case 0: do { *to++ = *from++;
  case 7: *to++ = *from++; case 6: *to++ = *from++; case 5: *to++ = *from++;
  case 4: *to++ = *from++; case 3: *to++ = *from++; case 2: *to++ = *from++;
  case 1: *to++ = *from++; } while (--n > 0); } }
int main(void){ char dst[32]; const char *src = "duff's device works!"; int k;
  for (k = 1; k <= 20; k += 7) { int m; for (m = 0; m < 32; m++) dst[m] = '.'; copy(dst, src, k); dst[k] = 0; printf("%s\n", dst); }
  return 0; }

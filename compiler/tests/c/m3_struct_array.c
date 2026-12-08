#include <stdio.h>
struct rgb { unsigned char r, g, b; };
struct img { int w, h; struct rgb px[4]; };
static void fill(struct img *im){ int i; for (i = 0; i < im->w * im->h; i++) { im->px[i].r = i; im->px[i].g = i * 2; im->px[i].b = 255 - i; } }
int main(void){ struct img im; im.w = 2; im.h = 2; fill(&im); struct rgb c = im.px[3];
 printf("%d %d %d %zu %zu\n", c.r, c.g, c.b, sizeof(struct rgb), sizeof(struct img)); return 0; }

#include <stdio.h>
int g[5] = {1, 2, 3}; char gs[] = "hey"; const char *names[] = {"a", "bb", "ccc"};
int main(void){ int a[4] = {0}; int b[] = {5, 6, 7}; char s[8] = "hi"; int m[2][3] = {{1,2,3},{4,5,6}};
 printf("%d %d %d %d %zu %s %zu\n", g[0], g[2], g[4], a[3], sizeof b / sizeof b[0], s, sizeof gs);
 printf("%s %s %d %d\n", names[1], names[2], m[1][2], m[0][1]); return 0; }

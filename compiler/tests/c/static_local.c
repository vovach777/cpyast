#include <stdio.h>
static int cnt(void){ static int n = 10; return n++; }
int main(void){ cnt(); cnt(); printf("%d\n", cnt()); return 0; }

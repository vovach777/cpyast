#include <stdio.h>
#define SQ(x) ((x)*(x))
#define CAT(a,b) a##b
#define STR(x) #x
#define P(...) printf(__VA_ARGS__)
int main(void){ int CAT(v,1)=5; P("%d %s\n", SQ(v1+1), STR(hi there)); return 0; }
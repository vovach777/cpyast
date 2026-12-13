#include <stdio.h>
const char *f(void){ return "lit"; }
int main(void){ long s=0; for(int i=0;i<200000;i++){ printf("%d\n", i&1); s += (f()==f()); } fprintf(stderr,"same=%ld\n",s); return 0; }

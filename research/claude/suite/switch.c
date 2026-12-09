#include <stdio.h>
int main(void){ int s=0; for(int i=0;i<5;i++) switch(i){ case 0: s+=1; case 1: s+=10; break; default: s+=100; } printf("%d\n",s); return 0; }
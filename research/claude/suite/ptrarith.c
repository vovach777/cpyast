#include <stdio.h>
int main(void){ int a[5]={1,2,3,4,5}; int *p=a+1; int *e=a+5; int s=0; while(p<e){ s+=*p; p=p+1; } printf("%d %d\n", s, (int)(e-a)); return 0; }
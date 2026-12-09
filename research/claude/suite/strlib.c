#include <stdio.h>
#include <string.h>
int main(void){ char b[32]; strcpy(b,"hello"); strcat(b," w"); printf("%zu %d %s\n", strlen(b), strcmp(b,"hello"), b); sprintf(b,"%05.1f|%-4d|%x",3.14159,7,255); puts(b); return 0; }
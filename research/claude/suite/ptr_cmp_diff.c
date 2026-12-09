#include <stdlib.h>
int main(void){
  int *a = malloc(4 * sizeof(int));
  int *b = malloc(4 * sizeof(int));
  int c = a < b;
  (void)c;
  free(a);
  free(b);
  return 0;
}

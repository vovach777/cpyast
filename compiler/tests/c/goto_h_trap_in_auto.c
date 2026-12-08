int main(void){ int x = 1; int k = 0;
loop:
  x = x * 3; k++;
  if (k < 40) goto loop;
  return x; }

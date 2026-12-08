#include <stdio.h>
static int lex(const char *s){ int n = 0, words = 0; int i = 0;
start: if (!s[i]) goto done; if (s[i] == ' ') { i++; goto start; } words++; goto word;
word:  if (!s[i]) goto done; if (s[i] == ' ') goto start; n++; i++; goto word;
done:  return words * 100 + n; }
int main(void){ printf("%d %d %d\n", lex("ab  cde f"), lex(""), lex("   x")); return 0; }

#include <stdio.h>
int foo = 5, ra = 9, x1 = 11, var2 = 22;
static int F(int v){ return v * 100; }
#define S(x) #x
#define XS(x) S(x)
#define CAT(a, b) a ## b
#define XCAT(a, b) CAT(a, b)
#define foo foo + 1
#define ra rb
#define rb ra
#define G F
#define F(x) ((x) + 1)
#define TWICE(f, x) f(f(x))
#define E(a, b) a b 7
#define FIRST(a, ...) a
#define V(fmt, ...) printf(fmt, __VA_ARGS__)
#define EMPTY
#define LONG_DEF(a) \
    ((a) * \
     10)
#define CMT(a) /* comment
                  spanning */ (a + 100)
#define N 4
#if (2 + 3) * N == 20 && !defined(NOPE) || 0
#define IFOK 1
#elif 1
#define IFOK 2
#else
#define IFOK 3
#endif
#if 'A' == 65 && UNDEFINED_ID == 0 && (1 ? 2 : 3) == 2 && (-1 < 0) && (0x10 >> 2) == 4
#define IF2 1
#else
#define IF2 0
#endif
#undef N
#define N 5
int main(void){ int pr = (F)(1);
  printf("%d %d %d %d %d\n", foo, ra, G(2), TWICE(F, 3), CAT(1, 2));
  printf("%d %d %d %d %d\n", XCAT(x, 1), CAT(var, 2), FIRST((1, 2), 3), E(, ), pr);
  V("%s %s %s|", S("a\n"), XS(N), S( a   +   b ));
  printf("%d %d %d %d %d%s\n", LONG_DEF(2), CMT(1), IFOK, IF2, N EMPTY, EMPTY "!");
  return 0; }

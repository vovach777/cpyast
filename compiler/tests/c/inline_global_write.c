/* Regression test: inlining a function (directly or transitively via a
 * loop-only-inlined intermediate) that assigns a global into a caller that
 * only reads that global must propagate the global declaration to the caller.
 */
#include <stdio.h>

static int g_line = 10;
static int g_acc = 0;

static void inner_set_line(int x) {
    g_line = x * 3 + 1;
}

/* Medium function: called in cold sites + 1 loop site so it is expanded in
 * place (loop_only_inline) before outer_reader inlines it in its loop. */
static int mid_step(int x) {
    int a = x + 1;
    int b = a * 2;
    int c = b - 3;
    int d = c ^ 5;
    int e = d + a;
    int f = e + b;
    int g = f + c;
    int h = g + d;
    int k = h + e;
    int m = k + f;
    int n = m + g;
    int p = n + h;
    int q = p + k;
    int r = q + m;
    int s = r + n;
    int t = s + p;
    int u = t + q;
    int v = u + r;
    int w = v + s;
    int z = w + t;
    inner_set_line(x);
    return z & 255;
}

static int outer_reader(int n) {
    int first = g_line;
    int sum = 0;
    for (int i = 1; i <= n; i++) {
        sum += mid_step(i);
        sum += g_line;
    }
    return first * 1000 + sum;
}

static int direct_reader(int x) {
    int before = g_line;
    inner_set_line(x);
    return before + g_line;
}

static void cold_calls(void) {
    g_acc += mid_step(1);
    g_acc += mid_step(2);
    g_acc += mid_step(3);
    g_acc += mid_step(4);
    g_acc += mid_step(5);
    g_acc += mid_step(6);
    g_acc += mid_step(7);
}

int main(void) {
    int r1 = outer_reader(4);
    int r2 = direct_reader(9);
    cold_calls();
    printf("%d %d %d %d\n", r1, r2, g_line, g_acc);
    return 0;
}

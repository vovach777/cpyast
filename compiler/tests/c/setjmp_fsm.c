#include <stdio.h>
#include <setjmp.h>

static jmp_buf g_env;
static jmp_buf g_outer;
static jmp_buf g_inner;

static void deep_with_frame(int depth, jmp_buf env, int val) {
    volatile char pad[4096];
    pad[0] = (char)depth;
    pad[4095] = (char)val;
    if (depth <= 0)
        longjmp(env, val);
    deep_with_frame(depth - 1, env, val);
}

static int test_if_eq0(void) {
    jmp_buf env;
    volatile int x = 10;
    if (setjmp(env) == 0) {
        x = 25;
        longjmp(env, 0);
    }
    return x;
}

static int test_if_not(void) {
    jmp_buf env;
    volatile int x = 1;
    if (!setjmp(env)) {
        x = 77;
        deep_with_frame(3, env, 9);
    }
    return x;
}

static int test_early_return(void) {
    jmp_buf env;
    volatile int x = 10;
    if (setjmp(env) != 0)
        return x;
    x = 88;
    deep_with_frame(2, env, 1);
    return -1;
}

static int test_loop_break_cont(void) {
    jmp_buf env;
    volatile int sum = 0;
    for (int i = 0; i < 6; i++) {
        if (setjmp(env) != 0) {
            if (i == 4) break;
            continue;
        }
        if (i == 2 || i == 4)
            longjmp(env, 1);
        sum += i + 1;
    }
    return sum;
}

static int test_switch(void) {
    jmp_buf env;
    volatile int acc = 0;
    switch (setjmp(env)) {
    case 0:
        acc += 1;
        longjmp(env, 2);
        break;
    case 1:
        acc += 100;
        break;
    case 2:
        acc += 20;
        longjmp(env, 1);
        break;
    default:
        acc += 999;
        break;
    }
    return acc;
}

static int test_bare_then_assign(void) {
    jmp_buf b1, b2;
    volatile int stage = 0;
    setjmp(b1);
    int r = setjmp(b2);
    if (r == 0) {
        stage = 5;
        longjmp(b2, 3);
    }
    return stage * 10 + r;
}

static int test_expr_hoist(void) {
    jmp_buf env;
    volatile int jumped = 0;
    int v = 100 + setjmp(env);
    if (!jumped) {
        jumped = 1;
        longjmp(env, 23);
    }
    return v;
}

static int test_frameless_loop(void) {
    volatile int cnt = 0;
    int r = setjmp(g_env);
    if (cnt < 20) {
        cnt = cnt + 1;
        deep_with_frame(2, g_env, cnt);
    }
    return cnt * 100 + r;
}

static int inner_catcher(int mode) {
    int r = setjmp(g_inner);
    if (r == 0) {
        if (mode == 0)
            deep_with_frame(2, g_inner, 7);
        else
            deep_with_frame(2, g_outer, 13);
    }
    return r;
}

static int test_nested_reraise(void) {
    int a = inner_catcher(0);
    int r = setjmp(g_outer);
    if (r == 0) {
        inner_catcher(1);
        return -1;
    }
    return a * 100 + r;
}

static int test_sigsetjmp(void) {
    sigjmp_buf senv;
    if (sigsetjmp(senv, 1) == 0) {
        siglongjmp(senv, 42);
    }
    return 42;
}

int main(void) {
    printf("if_eq0=%d\n", test_if_eq0());
    printf("if_not=%d\n", test_if_not());
    printf("early_ret=%d\n", test_early_return());
    printf("loop_bc=%d\n", test_loop_break_cont());
    printf("switch=%d\n", test_switch());
    printf("bare_assign=%d\n", test_bare_then_assign());
    printf("expr_hoist=%d\n", test_expr_hoist());
    printf("frameless=%d\n", test_frameless_loop());
    printf("nested=%d\n", test_nested_reraise());
    printf("sig=%d\n", test_sigsetjmp());
    return 0;
}

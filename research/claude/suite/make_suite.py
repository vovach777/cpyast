#!/usr/bin/env python3
"""Build the mandatory cpyast regression suite (compiler/tests/).

Usage: make_suite.py OUTDIR      (needs gcc; OTCC_PY=path of an otcc_py checkout, default ../otcc_py
                                  next to this repo: palic89, its ASan cases and the sykes2 port come from there)
Expected stdout comes from gcc; expected diagnostics are substrings of stderr.
"""
import json, os, re, shutil, subprocess, sys

PROBE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.environ.get('OTCC_PY', os.path.join(PROBE, '..', '..', '..', '..', 'otcc_py')))
OUT = sys.argv[1]
SRC = os.path.join(OUT, 'c')
os.makedirs(SRC, exist_ok=True)
cases = []


def put(name, code):
    path = os.path.join(SRC, name + '.c')
    open(path, 'w').write(code)
    return 'c/' + name + '.c'


def gcc_out(rel, args=(), stdin_rel=None):
    exe = os.path.join(OUT, '_gcc_bin')
    subprocess.run(['gcc', '-w', '-O0', os.path.join(OUT, rel), '-o', exe, '-lm'], check=True)
    inp = open(os.path.join(OUT, stdin_rel), 'rb').read() if stdin_rel else b''
    r = subprocess.run([exe, *args], input=inp, capture_output=True)
    os.remove(exe)
    return r.stdout, r.returncode


def run_case(name, code=None, file=None, args=(), stdin=None, flags=(), standalone=False, extra=()):
    for x in extra:  # files the source #includes by a relative "..." name
        shutil.copy(x, os.path.join(SRC, os.path.basename(x)))
    rel = put(name, code if code is not None else open(file).read())
    out, rc = gcc_out(rel, args, stdin)
    exp = 'c/' + name + '.out'
    open(os.path.join(OUT, exp), 'wb').write(out)
    cases.append(dict(name=name, src=rel, args=list(args), stdin=stdin, flags=list(flags),
                      standalone=standalone, expect_out=exp, expect_rc=rc))


def diag_case(name, err, code=None, file=None, args=(), flags=(), rc_nonzero=True):
    rel = put(name, code if code is not None else open(file).read())
    cases.append(dict(name=name, src=rel, args=list(args), stdin=None, flags=list(flags),
                      standalone=False, expect_err=err, expect_rc='nonzero' if rc_nonzero else 0))


P = lambda f: os.path.join(PROBE, f)

# --- integer model ---------------------------------------------------------
run_case('conv_probe', file=P('ring_probe.c'))
run_case('u64mul', file=P('u64mul.c'))
run_case('charsign', file=P('charsign.c'))
run_case('explicit_cast_wraps', file=P('cast.c'))
run_case('signed_bigint_no_trap', file=P('trapoff.c'))
diag_case('implicit_narrowing', 'implicit signed narrowing', file=P('narrow.c'))
diag_case('trap_overflow', 'signed integer overflow', file=P('trapoff.c'), flags=['--trap'])
for n, body in [('int_landing_loop', 'int x = 1; int i; for(i=0;i<40;i++) x = x*2; printf("%d\\n", x);'),
                ('int_landing_inc', 'int i = 2147483647 - argc + 1; i++; printf("%d\\n", i);'),
                ('int_landing_sum', 'int s = 0; int i; int a[4]; for(i=0;i<4;i++) a[i]=i*1000000000; for(i=0;i<4;i++) s += a[i]; printf("%d\\n", s);')]:
    diag_case(n, 'does not fit', code='#include <stdio.h>\nint main(int argc, char **argv){ %s return 0; }\n' % body)
run_case('unsigned_cells', code=r'''#include <stdio.h>
int main(void){ unsigned short a[2]; a[0]=65535; a[0]++; a[1]=a[0]-1; printf("%d %d\n",a[0],a[1]);
 unsigned short s = 65535; s += 2; printf("%d\n", s);
 unsigned u = 1; int i; for(i=0;i<40;i++) u = u*3; printf("%u\n", u);
 unsigned char buf[4]; unsigned char *p = buf; *p = 250; *p += 10; printf("%d\n", buf[0]);
 return 0; }
''')

# --- pointers -------------------------------------------------------------
run_case('ptr_inc', file=P('ptr.c'))
run_case('ptr_mixed', file=P('ptr_mixed.c'))          # B6: needs '<' on pointers
run_case('ptr_rel', file=P('ptr_rel.c'))
diag_case('ptr_cmp_diff', 'pointer comparison of different objects', file=P('ptr_cmp_diff.c'))
run_case('memset_memcpy', file=P('memset.c'))
run_case('argv', code='#include <stdio.h>\nint main(int argc, char **argv){ int i; for(i=1;i<argc;i++) printf("%s|", argv[i]); printf("%d\\n", argc); return argc; }\n', args=['a', 'bb'])

# --- memory safety (ASan on by default) -------------------------------------
diag_case('asan_after_block', 'after the block', file=P('asan.c'))
diag_case('use_after_free', 'use-after-free', file=P('uaf.c'))
diag_case('leak_report', 'leaked 1 block', file=P('leak.c'), rc_nonzero=False)
diag_case('b5_before_block_const', 'before the block', file=P('b5_asan_before_block.c'))
diag_case('b5_e5', 'before the block', file=P('b5_e5.c'))
diag_case('neg_var_idx', 'before the block', file=P('neg_var_idx.c'))
src = open(os.path.join(REPO, 'tests/test_asan_neg_idx.py')).read()
for n, c in re.findall(r'\("(\w+)", """(.*?)"""\)', src, re.S):
    diag_case('otcc_neg_' + n, 'before the block', code=c.replace('\\\\n', '\\n'))
vi = re.search(r'valid_interior = """(.*?)"""', src, re.S).group(1)
run_case('otcc_neg_valid_interior', code=vi.replace('\\\\n', '\\n'))

# --- preprocessor / library -----------------------------------------------
run_case('macros', file=P('macro.c'))
run_case('implicit_putchar', code='int main(void){ putchar(65); putchar(10); return 0; }\n')
diag_case('unknown_function', "'no_such' undeclared", code='int main(void){ no_such(); return 0; }\n')
run_case('sykes2_noinclude', file=os.path.join(REPO, 'research/claude/ioccc/sykes2_port.c'), args=['12:34:56'])

# --- M3 (goto is deliberately last, not here) ---------------------------------
for n in ['dowhile', 'multi_decl', 'static_local', 'typedef_misc', 'ternary_comma']:
    run_case(n, file=P('m3/' + n + '.c'))
for n in ['init_scalar_arr', 'init_designated', 'struct_basic', 'struct_array', 'union_enum',
          'switch_basic', 'funcptr', 'knr',
          'struct_byval', 'struct_byval_arr', 'init_brace_elision', 'nested', 'ptrarith_struct',
          'switch_more', 'union_ptr', 'struct_padding']:
    run_case('m3_' + n, file=P('m3/' + n + '.c'))
diag_case('m3_struct_asan', 'after the block', code='#include <stdlib.h>\nstruct e { int v[2]; };\nint main(void){ struct e *a = malloc(sizeof(struct e)); a[1].v[0] = 1; free(a); return 0; }\n')
for n in ['lib_offsetof', 'lib_qsort']:
    run_case(n, file=P('m3/' + n + '.c'))

# --- loops: C for -> Python for/range (semantics first, then codegen shape) ----
run_case('for_semantics', file=P('loops/for_semantics.c'))
run_case('for_canonical_perf', file=P('loops/for_canonical_perf.c'))
cases[-1]['py_min'] = {'in range(': 3}
cases[-1]['py_max'] = {'_rt.neg': 0}

# --- v7 hardening: overflow elision must stay sound; range edge cases ---------
for n in ['alias', 'viafunc', 'viamemcpy', 'viainput', 'globalarr']:
    diag_case('elide_' + n, 'does not fit', file=P('loops2/' + n + '.c'), args=['a'])
for n in ['loopvar_after', 'callmod', 'ptrbound', 'unsigned_down', 'neg2']:
    run_case('for_' + n, file=P('loops2/' + n + '.c'))

# --- goto (last milestone) ------------------------------------------------------
for n in ['g_fwd_nested', 'g_cleanup', 'g_backward', 'g_into_loop', 'g_duff', 'g_recursive',
          'g_with_for', 'g_switch_goto']:
    run_case('goto_' + n[2:], file=P('goto/' + n + '.c'))
diag_case('goto_undef_label', 'nowhere', file=P('goto/g_undef_label.c'))
for n in ['into_if', 'infloops', 'addr_local', 'mixed_range', 'state_machine', 'static_goto']:
    run_case('goto_h_' + n, file=P('goto/h_' + n + '.c'))
diag_case('goto_h_asan_in_auto', 'after the block', file=P('goto/h_asan_in_auto.c'))
diag_case('goto_h_trap_in_auto', 'does not fit', file=P('goto/h_trap_in_auto.c'))

# --- float / double (after goto; NumPy 2 required) -------------------------------
for n in ['f_arith', 'f_memory', 'f_math', 'sloane_2frames']:
    run_case('float_' + n.replace('f_', ''), file=P('float/' + n + '.c'))
# flib (literal args) dropped in v9: gcc folds cbrt(27.0) with MPFR at compile time -> 3, runtime glibc gives
# 3.0000000000000004; references must come from runtime libm calls (volatile inputs) -> flib_rt
for n in ['promo', 'fcmp', 'fstruct', 'fprint', 'fdomain', 'flib_rt']:
    run_case('float_h_' + n, file=P('float/' + n + '.c'))

# --- preprocessor (v13) -----------------------------------------------------------
for n in ['pp_multiline_call', 'pp_predef', 'pp_semantics', 'pp_if_char']:
    run_case(n, file=P('pp/' + n + '.c'))
run_case('pp_include_forms', file=P('pp/pp_include_forms.c'), extra=[P('pp/pp_local.h')])

# --- unsigned without the 2**150 ring (v14): mask by the type's own width ----------
# Every observation point of a pending u32 wrap (widening, ?:, double, switch, stores, constants
# wider than the target) and a differential fuzz over u32/u64 (fuzz_uring.py, fixed seeds).
run_case('uring_lazy', file=P('uring/lazy.c'))
cases[-1]['py_max'] = {'_M150': 0}
sys.path.insert(0, PROBE)
import fuzz_uring
for s in range(10):
    run_case('uring_fuzz_s%d' % s, code=fuzz_uring.program(s, 300))
cases[-1]['py_max'] = {'_M150': 0}
# shift count outside 0..width-1 is UB: caught by default, not only under --trap
diag_case('uring_shift_count_u', 'shift exponent',
          code='int main(int argc, char **argv){ unsigned u = 1; int n = 39 + argc; return (int)(u << n); }\n')
diag_case('uring_shift_count_s', 'shift exponent',
          code='int main(int argc, char **argv){ int s = 1; int n = 39 + argc; return s >> n; }\n')
diag_case('uring_shift_count_neg', 'shift exponent',
          code='int main(int argc, char **argv){ unsigned u = 8; int n = -argc; return (int)(u >> n); }\n')
# __int128 has no 128-bit type behind it: an error, not a silent unsigned int
diag_case('uring_int128', '__int128',
          code='#include <stdio.h>\nint main(void){ unsigned __int128 x = 1; printf("%d\\n", (int)sizeof(x)); return 0; }\n')

# --- palic89 (M1 gate): stream == gcc, standalone -o output too ----------------
img = os.path.join(OUT, 'img')
os.makedirs(img, exist_ok=True)
subprocess.run([sys.executable, os.path.join(REPO, 'examples/palic89/make_tests.py'), img],
               check=True, capture_output=True)
keep = ['noise_63x65.ppm', 'grad_1x37.ppm', 'extreme_80x80.ppm']
for f in os.listdir(img):
    if f not in keep:
        os.remove(os.path.join(img, f))
for k in keep:
    tag = k.split('.')[0]
    run_case('palic89_typed_enc_' + tag, file=os.path.join(REPO, 'examples/palic89/palic89_typed.c'),
             stdin='img/' + k, standalone=True)
    enc = 'c/palic89_typed_enc_' + tag + '.out'
    run_case('palic89_typed_dec_' + tag, file=os.path.join(REPO, 'examples/palic89/palic89_typed.c'),
             stdin=enc, standalone=True)
    run_case('palic89_codec_c_' + tag, file=os.path.join(REPO, 'examples/palic89/palic89_codec.c'),
             args=['c'], stdin='img/' + k, standalone=True)
    assert open(os.path.join(OUT, 'c/palic89_typed_dec_' + tag + '.out'), 'rb').read() == \
        open(os.path.join(img, k), 'rb').read()

json.dump(cases, open(os.path.join(OUT, 'cases.json'), 'w'), indent=1, ensure_ascii=False)
shutil.copy(os.path.join(PROBE, 'suite_run.py'), os.path.join(OUT, 'run.py'))
shutil.copy(os.path.join(PROBE, 'tests_README.md'), os.path.join(OUT, 'README.md'))
print(len(cases), 'cases ->', OUT)

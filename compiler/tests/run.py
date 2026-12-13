#!/usr/bin/env python3
"""cpyast regression suite. Usage: python3 tests/run.py [path/to/cpyast.py] [-k substr]

Every case runs `cpyast.py --run [flags] file -- args`; cases marked standalone also
compile with `-o` and run the produced .py on its own (no cpyast on the command line).
Prints one line per case and a final `PASS n/m`; exit code 1 if anything fails.
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
flt = None
if '-k' in argv:
    i = argv.index('-k'); flt = argv[i + 1]; del argv[i:i + 2]
CPY = os.path.abspath(argv[0]) if argv else os.path.join(HERE, '..', 'cpyast.py')
TIMEOUT = 120


ENV_O = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}  # -o output is standalone by default


def run(cmd, stdin_path, env=None, measure_rss=False):
    inp = open(os.path.join(HERE, stdin_path), 'rb').read() if stdin_path else b''
    if measure_rss and hasattr(os, 'wait4'):
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=HERE, env=env)
        try:
            if inp:
                p.stdin.write(inp)
            p.stdin.close()
            out_b = p.stdout.read()
            err_b = p.stderr.read()
            p.stdout.close(); p.stderr.close()
            _, st, ru = os.wait4(p.pid, 0)
            rc = os.waitstatus_to_exitcode(st)
            return rc, out_b, err_b.decode('utf-8', 'replace'), ru.ru_maxrss / 1024.0
        except Exception:
            p.kill()
            raise
    try:
        r = subprocess.run(cmd, input=inp, capture_output=True, timeout=TIMEOUT, cwd=HERE, env=env)
        res = (r.returncode, r.stdout, r.stderr.decode('utf-8', 'replace'))
        return (*res, None) if measure_rss else res
    except subprocess.TimeoutExpired:
        return ('timeout', b'', 'timeout', None) if measure_rss else ('timeout', b'', 'timeout')


def check(c, rc, out, err):
    if rc == 'timeout':
        return 'timeout'
    if 'expect_err' in c:
        if c['expect_err'] not in err:
            return 'stderr lacks %r; got %r' % (c['expect_err'], err.strip()[:120])
        if c['expect_rc'] == 'nonzero' and rc == 0:
            return 'rc 0, expected failure'
        if c['expect_rc'] == 0 and rc != 0:
            return 'rc %s, expected 0' % rc
        return None
    exp = open(os.path.join(HERE, c['expect_out']), 'rb').read()
    if out != exp:
        return 'stdout differs (%d vs %d bytes); stderr: %r' % (len(out), len(exp), err.strip()[:120])
    if rc != c['expect_rc']:
        return 'rc %s, expected %s' % (rc, c['expect_rc'])
    return None


try:
    import pycparser; _pv = pycparser.__version__
except Exception:
    _pv = 'missing'
print('python %s, pycparser %s' % (sys.version.split()[0], _pv))
cases = json.load(open(os.path.join(HERE, 'cases.json')))
ok = total = 0
tmp = tempfile.mkdtemp(prefix='cpyast_suite_')
for c in cases:
    if flt and flt not in c['name']:
        continue
    variants = [('run', [sys.executable, CPY, '--run', *c['flags'], c['src'], '--', *c['args']])]
    if c.get('py_min') or c.get('py_max'):
        variants.append(('codegen', None, os.path.join(tmp, c['name'] + '_cg.py')))
    if c.get('standalone'):
        py = os.path.join(tmp, c['name'] + '.py')
        variants.append(('-o', None, py))
    for v in variants:
        total += 1
        if v[0] == 'codegen':
            r = subprocess.run([sys.executable, CPY, '--use-rt', *c['flags'], c['src'], '-o', v[2]],
                               capture_output=True, cwd=HERE, stdin=subprocess.DEVNULL)
            bad = None
            if r.returncode != 0:
                bad = 'compile -o failed: %r' % r.stderr.decode()[:120]
            else:
                code = open(v[2]).read()
                for sub, k in (c.get('py_min') or {}).items():
                    if code.count(sub) < k:
                        bad = 'generated .py has %d x %r, need >= %d' % (code.count(sub), sub, k)
                for sub, k in (c.get('py_max') or {}).items():
                    if code.count(sub) > k:
                        bad = 'generated .py has %d x %r, need <= %d' % (code.count(sub), sub, k)
            name = c['name'] + ' [codegen]'
            if bad:
                print('FAIL %-40s %s' % (name, bad))
            else:
                ok += 1
                print('ok   %s' % name)
            continue
        if v[0] == '-o':
            r = subprocess.run([sys.executable, CPY, *c['flags'], c['src'], '-o', v[2]],
                               capture_output=True, cwd=HERE, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                bad = 'compile -o failed: %r' % r.stderr.decode()[:120]
            else:
                if 'max_rss_mb' in c:
                    rc, out_b, err_s, rss_mb = run([sys.executable, v[2], *c['args']], c['stdin'], ENV_O, measure_rss=True)
                    bad = check(c, rc, out_b, err_s)
                    if bad is None and rss_mb is not None and rss_mb > c['max_rss_mb']:
                        bad = 'peak RSS %.1f MB > limit %s MB' % (rss_mb, c['max_rss_mb'])
                else:
                    bad = check(c, *run([sys.executable, v[2], *c['args']], c['stdin'], ENV_O))
        else:
            bad = check(c, *run(v[1], c['stdin']))
        name = c['name'] + ('' if v[0] == 'run' else ' [-o]')
        if bad:
            print('FAIL %-40s %s' % (name, bad))
        else:
            ok += 1
            print('ok   %s' % name)
print('PASS %d/%d' % (ok, total) if ok == total else 'FAIL %d/%d passed' % (ok, total))
sys.exit(0 if ok == total else 1)

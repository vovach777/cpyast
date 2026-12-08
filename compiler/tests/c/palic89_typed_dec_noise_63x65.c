/*
 * palic89.c - PALIC-1 in plain scalar C89, entropy layer rANS on 32-bit int.
 *
 * Same model as PALIC-1 (github.com/vovach777/palic @ 823f804):
 *   RCT (U = R-G, V = B-G, Y = G + ((U+V+2)>>2), V -= U>>2), MED prediction,
 *   residuals wrapped to 9 bits (U, V) / 8 bits (Y) and zigzagged,
 *   chroma S = zU + zV with zU as a truncated binary code in 0..S, luma zY,
 *   value = symbol (bit width 0..10) + raw mantissa bits,
 *   tiles 64x64, one window of 4096 values per tile with its exact histogram,
 *   one rANS state (no interleaving).
 *
 * Differences from PALIC-1:
 *   - rANS state is an int in [2^23, 2^31), byte-wise renormalisation (as ryg's rans_byte);
 *     no 64-bit state, no reciprocal, plain / and %;
 *   - one band for the whole image (no band index, no threads), one rANS state instead of four;
 *   - bit width by a table (no data-dependent loop);
 *   - stdin -> stdout; the mode is chosen by the input: "P6" compresses, "P89\0" decompresses.
 *
 * Arithmetic rule: every value stays in 0..2^31-1 or is a small signed number;
 * no signed overflow, no right shift and no & of a negative number.
 * So int32 (gcc), int64 and unbounded integers give the same stream.
 *
 * Subset on purpose (for the OTCC dialect): only int and int*, no struct, no unsigned,
 * no #define, bytes kept in int arrays, I/O through getchar/putchar/printf.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---- constants (globals, not #define: the OTCC dialect drops # lines) ---- */
int TILE = 64;
int WLOG = 12;
int W = 4096;
int NSYM = 11;
int RANS_L = 8388608; /* 2^23 */

/* ---- rANS states and byte buffers ---- */
int rs;      /* the rANS state */
unsigned char *obuf;   /* encoder output, filled from the end */
int opos;
unsigned char *ibuf;   /* decoder input */
int ipos;
int iend;

unsigned char *BWT;   /* bit width of 0..8191, filled once */

void bw_init()
{
    int v;
    int n;
    BWT = malloc(8192 * sizeof(unsigned char));
    BWT[0] = 0;
    v = 1;
    n = 1;
    while (v < 8192) {
        if (v == (1 << n)) n = n + 1;
        BWT[v] = n;
        v = v + 1;
    }
}

/* v in 0..8191: values <= 1022, histogram remainders <= 4096, split m <= 1023 */
int bit_width(int v)
{
#ifdef __OTCC_PY__
    return __bitwidth(v);
#else
    return BWT[v];
#endif
}

/* floor(v / 4) for any small v, without shifting a negative number */
int asr2(int v)
{
    if (v >= 0) return v >> 2;
    return -((-v - 1) >> 2) - 1;
}

int min_int(int a, int b)
{
    if (a < b) return a;
    return b;
}

/* ================= encoder ================= */

void enc_emit(int b)
{
    opos = opos - 1;
    obuf[opos] = b;
}

/* push n raw bits (0 <= n <= 23) into the state */
void enc_raw(int v, int n)
{
    int x;
    if (n == 0) return;
    x = rs;
    while ((x >> (31 - n)) != 0) {
        enc_emit(x & 255);
        x = x >> 8;
    }
    rs = (x << n) | v;
}

/* encode a symbol with frequency freq (1..4096) and cumulative start */
void enc_sym(int freq, int start)
{
    int x;
    x = rs;
    while ((x >> 19) >= freq) {   /* x >= freq * 2^19, without forming 2^31 */
        enc_emit(x & 255);
        x = x >> 8;
    }
    rs = (x / freq) * W + x % freq + start;
}

void enc_value(int s, int z, unsigned short *freq, unsigned short *start)
{
    if (s > 1) enc_raw(z - (1 << (s - 1)), s - 1);
    enc_sym(freq[s], start[s]);
}

/* truncated binary code of v in [0, m), layout as in PALIC-1 */
void enc_split(int v, int m)
{
    int kk;
    int u;
    int is_long;
    int t;
    int code;
    kk = bit_width(m) - 1;
    u = (2 << kk) - m;
    is_long = 0;
    if (v >= u) is_long = 1;
    t = v + u;
    code = v;
    if (is_long) code = (t >> 1) | ((t & 1) << kk);
    enc_raw(code, kk + is_long);
}

void enc_histogram(unsigned short *freq, unsigned short *start)
{
    int m;
    int i;
    int f;
    int left;
    m = 0;
    while (m < NSYM - 1 && start[m] < W) m = m + 1;
    i = m - 1;
    while (i >= 0) {
        f = freq[i];
        left = W - start[i];
        if (f) enc_raw(f, bit_width(left));
        if (f == 0) enc_raw(1, 1);
        else enc_raw(0, 1);
        i = i - 1;
    }
}

/* encode n values of zz (and split if not 0); returns the number of bytes, which are
   obuf[opos .. cap-1] */
void encode_plane(unsigned short *zz, int n, unsigned short *split)
{
    int nwin;
    int win;
    int base;
    int count;
    int i;
    int s;
    int c;
    unsigned short *val;
    unsigned char *sym;
    unsigned short *spl;
    unsigned short *freq;
    unsigned short *start;
    int x;
    int j;

    val = malloc(W * sizeof(unsigned short));
    sym = malloc(W * sizeof(unsigned char));
    spl = malloc(W * sizeof(unsigned short));
    freq = malloc(16 * sizeof(unsigned short));
    start = malloc(16 * sizeof(unsigned short));
    rs = RANS_L;

    nwin = (n + W - 1) / W;
    win = nwin - 1;
    while (win >= 0) {
        base = win * W;
        count = min_int(W, n - base);
        i = 0;
        while (i < W) {
            if (i < count) {
                val[i] = zz[base + i];
                if (split) spl[i] = split[base + i];
                else spl[i] = 0;
            } else {
                val[i] = 0;
                spl[i] = 0;
            }
            sym[i] = bit_width(val[i]);
            i = i + 1;
        }
        memset(freq, 0, 16 * sizeof(unsigned short));
        memset(start, 0, 16 * sizeof(unsigned short));
        i = 0;
        while (i < W) {
            freq[sym[i]] = freq[sym[i]] + 1;
            i = i + 1;
        }
        c = 0;
        s = 0;
        while (s < NSYM) {
            start[s] = c;
            c = c + freq[s];
            s = s + 1;
        }

        /* backwards: the last value first */
        j = W - 1;
        while (j >= 0) {
            if (split) enc_split(spl[j], val[j] + 1);
            enc_value(sym[j], val[j], freq, start);
            j = j - 1;
        }
        enc_histogram(freq, start);
        win = win - 1;
    }

    /* final state, high byte first */
    x = rs;
    enc_emit(x & 255);
    enc_emit((x >> 8) & 255);
    enc_emit((x >> 16) & 255);
    enc_emit(x >> 24);
    free(val);
    free(sym);
    free(spl);
    free(freq);
    free(start);
}

/* ================= decoder ================= */

int rd()
{
    int b;
    if (ipos >= iend) return 0;
    b = ibuf[ipos];
    ipos = ipos + 1;
    return b;
}

int dec_raw(int n)
{
    int x;
    int v;
    if (n == 0) return 0;
    x = rs;
    v = x & ((1 << n) - 1);
    x = x >> n;
    while (x < RANS_L) x = (x << 8) | rd();
    rs = x;
    return v;
}

void dec_histogram(unsigned short *freq, unsigned short *start)
{
    int left;
    int cum;
    int i;
    int f;
    left = W;
    cum = 0;
    i = 0;
    while (i < NSYM - 1) {
        start[i] = cum;
        f = 0;
        if (left) {
            if (dec_raw(1) == 0) f = dec_raw(bit_width(left));
        }
        freq[i] = f;
        cum = cum + f;
        left = left - f;
        i = i + 1;
    }
    start[NSYM - 1] = cum;
    freq[NSYM - 1] = left;
    start[NSYM] = W;
}

/* decode one value into dst[di] (and its split part into sp[di] if sp != 0) */
void dec_value(unsigned short *freq, unsigned short *start, unsigned short *dst, unsigned short *sp, int di)
{
    int x;
    int r;
    int s;
    int z;
    int m;
    int kk;
    int u;
    int prefix;
    int is_long;
    int t;

    x = rs;
    r = x & (W - 1);
    s = 0;
    while (s < NSYM - 1 && start[s + 1] <= r) s = s + 1;
    x = freq[s] * (x >> WLOG) + r - start[s];
    while (x < RANS_L) x = (x << 8) | rd();
    rs = x;

    z = s;
    if (s > 1) z = (1 << (s - 1)) + dec_raw(s - 1);
    dst[di] = z;

    if (sp) {
        m = z + 1;
        kk = bit_width(m) - 1;
        u = (2 << kk) - m;
        x = rs;
        prefix = x & ((1 << kk) - 1);
        is_long = 0;
        if (prefix >= u) is_long = 1;
        t = (prefix << 1) | ((x >> kk) & 1);
        if (is_long) sp[di] = t - u;
        else sp[di] = prefix;
        x = x >> (kk + is_long);
        while (x < RANS_L) x = (x << 8) | rd();
        rs = x;
    }
}

/* zz and split need room for n rounded up to a whole window */
void decode_plane(int n, unsigned short *zz, unsigned short *split)
{
    int nwin;
    int win;
    int i;
    unsigned short *freq;
    unsigned short *start;

    freq = malloc(16 * sizeof(unsigned short));
    start = malloc(16 * sizeof(unsigned short));
    rs = rd() << 24;
    rs = rs | (rd() << 16);
    rs = rs | (rd() << 8);
    rs = rs | rd();
    nwin = (n + W - 1) / W;
    win = 0;
    while (win < nwin) {
        dec_histogram(freq, start);
        i = 0;
        while (i < W) {
            dec_value(freq, start, zz, split, win * W + i);
            i = i + 1;
        }
        win = win + 1;
    }
    free(freq);
    free(start);
}

/* ================= model ================= */

/* position in the stream of pixel x0 of row y (tile order, raster inside a tile) */
int seg_pos(int y, int x0, int width, int height)
{
    int ty;
    int yy;
    int th;
    int tw;
    ty = y / TILE;
    yy = y % TILE;
    th = min_int(TILE, height - ty * TILE);
    tw = min_int(TILE, width - x0);
    return ty * TILE * width + x0 * th + yy * tw;
}

int med(int a, int b, int c)
{
    int lo;
    int hi;
    int p;
    lo = a;
    hi = b;
    if (b < a) {
        lo = b;
        hi = a;
    }
    p = a + b - c;
    if (p < lo) p = lo;
    if (p > hi) p = hi;
    return p;
}

/* residual e (-510..510) -> 9-bit wrap -> zigzag */
int zz9(int e)
{
    int r;
    r = ((e + 1280) & 511) - 256;
    if (r >= 0) return r + r;
    return -r - r - 1;
}

/* residual e (-255..255) -> 8-bit wrap -> zigzag */
int zz8(int e)
{
    int r;
    r = (e + 512) & 255;
    if (r > 127) r = r - 256;
    if (r >= 0) return r + r;
    return -r - r - 1;
}

int unzz(int q)
{
    if (q & 1) return -((q + 1) >> 1);
    return q >> 1;
}

/* ================= I/O ================= */

unsigned char *inb;   /* the whole stdin */
int inlen;

void read_all()
{
    int cap;
    int c;
    unsigned char *nb;
    cap = 1 << 16;
    inb = malloc(cap);
    inlen = 0;
    c = getchar();
    while (c != -1) {
        if (inlen == cap) {
            nb = malloc(cap * 2);
            memcpy(nb, inb, cap);
            free(inb);
            inb = nb;
            cap = cap * 2;
        }
        inb[inlen] = c;
        inlen = inlen + 1;
        c = getchar();
    }
}

int hpos;

int is_space(int c)
{
    return c == 32 || c == 9 || c == 10 || c == 13 || c == 11 || c == 12;
}

/* next decimal number of the PPM header, skipping whitespace and # comments */
int header_num()
{
    int v;
    int c;
    while (hpos < inlen) {
        c = inb[hpos];
        if (c == 35) {
            while (hpos < inlen && inb[hpos] != 10) hpos = hpos + 1;
        } else if (is_space(c)) {
            hpos = hpos + 1;
        } else {
            v = 0;
            while (hpos < inlen && inb[hpos] >= 48 && inb[hpos] <= 57) {
                v = v * 10 + inb[hpos] - 48;
                hpos = hpos + 1;
            }
            return v;
        }
    }
    return -1;
}

void put_le(int v, int nbytes)
{
    int i;
    i = 0;
    while (i < nbytes) {
        putchar(v & 255);
        v = v >> 8;
        i = i + 1;
    }
}

int get_le(int at, int nbytes)
{
    int v;
    int i;
    v = 0;
    i = nbytes - 1;
    while (i >= 0) {
        v = (v << 8) | inb[at + i];
        i = i - 1;
    }
    return v;
}

/* ================= compress / decompress ================= */

int compress()
{
    int width;
    int height;
    int maxval;
    int n;
    int npad;
    unsigned short *S;
    unsigned short *ZU;
    unsigned short *ZY;
    unsigned short *zu;
    unsigned short *zv;
    unsigned char *zl;
    short *cu;
    short *cv;
    unsigned char *cy;
    short *pu;
    short *pv;
    unsigned char *py;
    short *tmps;
    unsigned char *tmpb;
    int y;
    int x;
    int x0;
    int len;
    int pos;
    int i;
    int R;
    int G;
    int B;
    int U;
    int V;
    int cap;
    int clen;
    int cstart;
    unsigned char *cbytes;

    hpos = 2;
    width = header_num();
    height = header_num();
    maxval = header_num();
    hpos = hpos + 1; /* the single whitespace after maxval */
    if (width < 1 || height < 1 || width > 65535 || height > 65535 || maxval != 255) {
        printf("palic89: bad PPM header\n");
        return 1;
    }
    if (height > 40000000 / width) {
        printf("palic89: image too large\n");
        return 1;
    }
    n = width * height;
    if (inlen - hpos < n * 3) {
        printf("palic89: truncated PPM\n");
        return 1;
    }
    npad = n + W;
    S = malloc(npad * sizeof(unsigned short));
    ZU = malloc(npad * sizeof(unsigned short));
    ZY = malloc(npad * sizeof(unsigned short));
    zu = malloc(width * sizeof(unsigned short));
    zv = malloc(width * sizeof(unsigned short));
    zl = malloc(width * sizeof(unsigned char));
    cu = malloc(width * sizeof(short));
    cv = malloc(width * sizeof(short));
    cy = malloc(width * sizeof(unsigned char));
    pu = malloc(width * sizeof(short));
    pv = malloc(width * sizeof(short));
    py = malloc(width * sizeof(unsigned char));

    y = 0;
    while (y < height) {
        /* RCT */
        x = 0;
        while (x < width) {
            i = hpos + (y * width + x) * 3;
            R = inb[i];
            G = inb[i + 1];
            B = inb[i + 2];
            U = R - G;
            V = B - G;
            cu[x] = U;
            cv[x] = V - asr2(U);
            cy[x] = G + asr2(U + V + 2);
            x = x + 1;
        }
        /* prediction */
        if (y == 0) {
            zu[0] = zz9(cu[0]);
            zv[0] = zz9(cv[0]);
            zl[0] = zz8(cy[0]);
            x = 1;
            while (x < width) {
                zu[x] = zz9(cu[x] - cu[x - 1]);
                zv[x] = zz9(cv[x] - cv[x - 1]);
                zl[x] = zz8(cy[x] - cy[x - 1]);
                x = x + 1;
            }
        } else {
            zu[0] = zz9(cu[0] - pu[0]);
            zv[0] = zz9(cv[0] - pv[0]);
            zl[0] = zz8(cy[0] - py[0]);
            x = 1;
            while (x < width) {
                zu[x] = zz9(cu[x] - med(cu[x - 1], pu[x], pu[x - 1]));
                zv[x] = zz9(cv[x] - med(cv[x - 1], pv[x], pv[x - 1]));
                zl[x] = zz8(cy[x] - med(cy[x - 1], py[x], py[x - 1]));
                x = x + 1;
            }
        }
        /* to tile order */
        x0 = 0;
        while (x0 < width) {
            len = min_int(TILE, width - x0);
            pos = seg_pos(y, x0, width, height);
            i = 0;
            while (i < len) {
                S[pos + i] = zu[x0 + i] + zv[x0 + i];
                ZU[pos + i] = zu[x0 + i];
                ZY[pos + i] = zl[x0 + i];
                i = i + 1;
            }
            x0 = x0 + TILE;
        }
        /* swap current and up rows */
        tmps = cu; cu = pu; pu = tmps;
        tmps = cv; cv = pv; pv = tmps;
        tmpb = cy; cy = py; py = tmpb;
        y = y + 1;
    }

    /* entropy coding: chroma first (kept), then luma */
    cap = 5 * npad + 64 * (npad / W + 1) + 64;
    obuf = malloc(cap);
    opos = cap;
    encode_plane(S, n, ZU);
    clen = cap - opos;
    cstart = opos;
    cbytes = obuf;
    obuf = malloc(cap);
    opos = cap;
    encode_plane(ZY, n, 0);

    putchar(80); putchar(56); putchar(57); putchar(0);  /* "P89\0" */
    put_le(width, 2);
    put_le(height, 2);
    put_le(clen, 4);
    i = cstart;
    while (i < cap) {
        putchar(cbytes[i]);
        i = i + 1;
    }
    i = opos;
    while (i < cap) {
        putchar(obuf[i]);
        i = i + 1;
    }
    return 0;
}

int decompress()
{
    int width;
    int height;
    int n;
    int npad;
    int clen;
    unsigned short *S;
    unsigned short *ZU;
    unsigned short *ZY;
    short *cu;
    short *cv;
    unsigned char *cy;
    short *pu;
    short *pv;
    unsigned char *py;
    short *tmps;
    unsigned char *tmpb;
    int y;
    int x;
    int x0;
    int len;
    int pos;
    int i;
    int eu;
    int ev;
    int el;
    int u;
    int v;
    int l;
    int V;
    int g;

    if (inlen < 12) {
        printf("palic89: truncated stream\n");
        return 1;
    }
    width = get_le(4, 2);
    height = get_le(6, 2);
    clen = get_le(8, 4);
    n = width * height;
    npad = n + W;
    S = malloc(npad * sizeof(unsigned short));
    ZU = malloc(npad * sizeof(unsigned short));
    ZY = malloc(npad * sizeof(unsigned short));

    ibuf = inb;
    ipos = 12;
    iend = 12 + clen;
    decode_plane(n, S, ZU);
    ipos = 12 + clen;
    iend = inlen;
    decode_plane(n, ZY, 0);

    cu = malloc(width * sizeof(short));
    cv = malloc(width * sizeof(short));
    cy = malloc(width * sizeof(unsigned char));
    pu = malloc(width * sizeof(short));
    pv = malloc(width * sizeof(short));
    py = malloc(width * sizeof(unsigned char));

    printf("P6\n%d %d\n255\n", width, height);
    y = 0;
    while (y < height) {
        x0 = 0;
        while (x0 < width) {
            len = min_int(TILE, width - x0);
            pos = seg_pos(y, x0, width, height);
            i = 0;
            while (i < len) {
                x = x0 + i;
                eu = unzz(ZU[pos + i]);
                ev = unzz(S[pos + i] - ZU[pos + i]);
                el = unzz(ZY[pos + i]);
                if (y == 0) {
                    if (x == 0) {
                        u = eu;
                        v = ev;
                        l = el;
                    } else {
                        u = cu[x - 1] + eu;
                        v = cv[x - 1] + ev;
                        l = cy[x - 1] + el;
                    }
                } else if (x == 0) {
                    u = pu[0] + eu;
                    v = pv[0] + ev;
                    l = py[0] + el;
                } else {
                    u = med(cu[x - 1], pu[x], pu[x - 1]) + eu;
                    v = med(cv[x - 1], pv[x], pv[x - 1]) + ev;
                    l = med(cy[x - 1], py[x], py[x - 1]) + el;
                }
                cu[x] = ((u + 1280) & 511) - 256;
                cv[x] = ((v + 1280) & 511) - 256;
                cy[x] = (l + 512) & 255;
                i = i + 1;
            }
            x0 = x0 + TILE;
        }
        /* inverse RCT */
        x = 0;
        while (x < width) {
            V = cv[x] + asr2(cu[x]);
            g = cy[x] - asr2(cu[x] + V + 2);
            putchar(cu[x] + g);
            putchar(g);
            putchar(V + g);
            x = x + 1;
        }
        tmps = cu; cu = pu; pu = tmps;
        tmps = cv; cv = pv; pv = tmps;
        tmpb = cy; cy = py; py = tmpb;
        y = y + 1;
    }
    return 0;
}

int main()
{
    bw_init();
    read_all();
    if (inlen >= 2 && inb[0] == 80 && inb[1] == 54) return compress();
    if (inlen >= 4 && inb[0] == 80 && inb[1] == 56 && inb[2] == 57 && inb[3] == 0) return decompress();
    printf("palic89: input is neither PPM P6 nor P89\n");
    return 1;
}

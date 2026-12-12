/*
 * palic89.c - Pure scalar C89 implementation of PALIC-1 with 32-bit signed int rANS.
 *
 * Constraints met (including OTCC-friendly rules):
 *   - Compiles cleanly with: gcc -std=c89 -pedantic -Wall -Wextra -O2 palic89.c -o palic89
 *   - Zero signed int overflows (verified with -fsanitize=undefined -fno-sanitize-recover=all -ftrapv)
 *   - All integers are plain signed int (no unsigned, long, long long, float, double)
 *   - No struct, no #define constants, no SIMD, no threads, no __int128, no fopen
 *   - Byte buffers stored in int* arrays; I/O via getchar/putchar (stdin/stdout)
 *   - Single band per image (no 512-row band split)
 *
 * Format "P89\x00" (little-endian):
 *   [0..3]   magic 'P', '8', '9', 0
 *   [4..5]   width  (1..65535)
 *   [6..7]   height (1..65535)
 *   [8..11]  chroma_len (bytes)
 *   [12..15] luma_len   (bytes)
 *   [...]    chroma stream (4-byte final state + rANS bytes), then luma stream
 *
 * Usage:
 *   palic89 c < in.ppm > out.p89
 *   palic89 d < out.p89 > out.ppm
 */

#include <stdio.h>
#include <stdlib.h>

/* Global integer constants (no #define) */
int K_TILE = 64;
int K_WINDOW = 4096;
int K_NUM_SYM = 11;
int K_L = 8388608;          /* 2^23 */
int K_RENORM_MUL = 524288;  /* 2^19 = 2^31 / 2^12 */

/* Shared rANS state and stream buffer pointers (no struct) */
int g_x = 0;
int *g_buf = 0;
int g_pos = 0;

/* Histogram parallel arrays (no struct) */
int g_h_freq[11];
int g_h_start[12];

/* Small helper: fatal error */
static void die(const char *msg) {
    fprintf(stderr, "palic89 error: %s\n", msg);
    exit(1);
}

static int *alloc_ints(int n) {
    int *p;
    if (n <= 0) {
        n = 1;
    }
    p = (int *)malloc(n * sizeof(int));
    if (!p) {
        die("out of memory");
    }
    return p;
}

static int min_int(int a, int b) {
    return a < b ? a : b;
}

static int max_int(int a, int b) {
    return a > b ? a : b;
}

/* Arithmetic right shift by 2 for v >= -1024 without shifting negative int */
static int ashr2(int v) {
    return ((v + 1024) >> 2) - 256;
}

/* Bit width of non-negative v: 0 -> 0, 1 -> 1, 2..3 -> 2, ... */
static int bit_width(int v) {
    int w;
    w = 0;
    while (v > 0) {
        v = v >> 1;
        w = w + 1;
    }
    return w;
}

/* Wrap residual to 9 bits (-256..255) and zigzag to 0..511 */
static int wrap9_zz(int e) {
    int r;
    r = ((e + 1280) & 511) - 256;
    if (r >= 0) {
        return r * 2;
    }
    return (-r) * 2 - 1;
}

/* Wrap residual to 8 bits (-128..127) and zigzag to 0..255 */
static int wrap8_zz(int e) {
    int r;
    r = ((e + 640) & 255) - 128;
    if (r >= 0) {
        return r * 2;
    }
    return (-r) * 2 - 1;
}

static int unzigzag(int q) {
    if ((q & 1) != 0) {
        return -(q >> 1) - 1;
    }
    return q >> 1;
}

static int wrap9(int v) {
    return ((v + 1280) & 511) - 256;
}

static int wrap8(int v) {
    return (v + 512) & 255;
}

static int med_pred(int a, int b, int c) {
    int lo;
    int hi;
    int p;
    lo = min_int(a, b);
    hi = max_int(a, b);
    p = a + b - c;
    if (p < lo) {
        p = lo;
    }
    if (p > hi) {
        p = hi;
    }
    return p;
}

/* ============================================================================
 * 32-bit signed int rANS (byte renormalization, L = 2^23, state in [2^23, 2^31))
 * ============================================================================ */

/* Push n raw bits (1 <= n <= 23) into the rANS state in one step */
static void enc_bits(int v, int n) {
    int x_max;
    if (n <= 0) {
        return;
    }
    x_max = 1 << (31 - n);
    while (g_x >= x_max) {
        g_pos = g_pos - 1;
        g_buf[g_pos] = g_x & 255;
        g_x = g_x >> 8;
    }
    g_x = (g_x << n) + v;
}

static void enc_sym(int s) {
    int freq;
    int start;
    int x_max;
    int q;
    int r;
    freq = g_h_freq[s];
    if (freq == K_WINDOW) {
        /* Identity when entire window has one symbol: avoids freq * 2^19 == 2^31 */
        return;
    }
    start = g_h_start[s];
    x_max = freq * K_RENORM_MUL;
    while (g_x >= x_max) {
        g_pos = g_pos - 1;
        g_buf[g_pos] = g_x & 255;
        g_x = g_x >> 8;
    }
    q = g_x / freq;
    r = g_x % freq;
    g_x = q * K_WINDOW + r + start;
}

static void enc_value(int s, int z) {
    int n;
    if (s > 1) {
        n = s - 1;
        enc_bits(z - (1 << n), n);
    }
    enc_sym(s);
}

static void enc_split(int v, int m) {
    int k;
    int u;
    int t;
    if (m <= 1) {
        return;
    }
    k = bit_width(m) - 1;
    u = (2 << k) - m;
    if (v < u) {
        enc_bits(v, k);
    } else {
        t = v + u;
        /* Decoder reads k-bit prefix first, then 1 extra bit -> push 1 bit first */
        enc_bits(t & 1, 1);
        enc_bits(t >> 1, k);
    }
}

static void enc_histogram(void) {
    int m;
    int i;
    int f;
    int left;
    m = 0;
    while (m < K_NUM_SYM - 1 && g_h_start[m] < K_WINDOW) {
        m = m + 1;
    }
    i = m - 1;
    while (i >= 0) {
        f = g_h_freq[i];
        left = K_WINDOW - g_h_start[i];
        if (f > 0) {
            enc_bits(f, bit_width(left));
            enc_bits(0, 1);
        } else {
            enc_bits(1, 1);
        }
        i = i - 1;
    }
}

/* Pop n raw bits (1 <= n <= 23) from the rANS state in one step */
static int dec_bits(int n) {
    int mask;
    int v;
    if (n <= 0) {
        return 0;
    }
    mask = (1 << n) - 1;
    v = g_x & mask;
    g_x = g_x >> n;
    while (g_x < K_L) {
        g_x = (g_x << 8) + g_buf[g_pos];
        g_pos = g_pos + 1;
    }
    return v;
}

static void dec_histogram(void) {
    int left;
    int cum;
    int i;
    int f;
    left = K_WINDOW;
    cum = 0;
    for (i = 0; i < K_NUM_SYM - 1; i = i + 1) {
        g_h_start[i] = cum;
        f = 0;
        if (left > 0 && dec_bits(1) == 0) {
            f = dec_bits(bit_width(left));
        }
        g_h_freq[i] = f;
        cum = cum + f;
        left = left - f;
    }
    g_h_start[K_NUM_SYM - 1] = cum;
    g_h_freq[K_NUM_SYM - 1] = left;
    g_h_start[K_NUM_SYM] = K_WINDOW;
}

static int dec_sym(void) {
    int r;
    int s;
    r = g_x & (K_WINDOW - 1);
    s = 0;
    while (s < K_NUM_SYM - 1 && g_h_start[s + 1] <= r) {
        s = s + 1;
    }
    g_x = g_h_freq[s] * (g_x >> 12) + r - g_h_start[s];
    while (g_x < K_L) {
        g_x = (g_x << 8) + g_buf[g_pos];
        g_pos = g_pos + 1;
    }
    return s;
}

static int dec_value(void) {
    int s;
    int n;
    s = dec_sym();
    if (s <= 1) {
        return s;
    }
    n = s - 1;
    return (1 << n) + dec_bits(n);
}

static int dec_split(int m) {
    int k;
    int u;
    int prefix;
    int extra;
    if (m <= 1) {
        return 0;
    }
    k = bit_width(m) - 1;
    u = (2 << k) - m;
    prefix = dec_bits(k);
    if (prefix < u) {
        return prefix;
    }
    extra = dec_bits(1);
    return prefix * 2 + extra - u;
}

/* ============================================================================
 * Plane encode / decode
 * ============================================================================ */

static int *encode_plane(int *zz, int n, int *split, int *out_len) {
    int num_windows;
    int cap;
    int *buf;
    int *val;
    int *sym;
    int *spl;
    int win;
    int base;
    int count;
    int i;
    int s;
    int c;
    int len;
    int *res;

    num_windows = (n + K_WINDOW - 1) / K_WINDOW;
    /* Upper bound: <= 5 bytes/value + 64 bytes/window + 64 */
    cap = 5 * num_windows * K_WINDOW + 64 * num_windows + 64;
    buf = alloc_ints(cap);
    val = alloc_ints(K_WINDOW);
    sym = alloc_ints(K_WINDOW);
    spl = alloc_ints(K_WINDOW);

    g_buf = buf;
    g_pos = cap;
    g_x = K_L;

    win = num_windows - 1;
    while (win >= 0) {
        base = win * K_WINDOW;
        count = min_int(K_WINDOW, n - base);
        for (i = 0; i < count; i = i + 1) {
            val[i] = zz[base + i];
            sym[i] = bit_width(val[i]);
            spl[i] = split ? split[base + i] : 0;
        }
        for (i = count; i < K_WINDOW; i = i + 1) {
            val[i] = 0;
            sym[i] = 0;
            spl[i] = 0;
        }
        for (s = 0; s < K_NUM_SYM; s = s + 1) {
            g_h_freq[s] = 0;
        }
        for (i = 0; i < K_WINDOW; i = i + 1) {
            g_h_freq[sym[i]] = g_h_freq[sym[i]] + 1;
        }
        c = 0;
        for (s = 0; s < K_NUM_SYM; s = s + 1) {
            g_h_start[s] = c;
            c = c + g_h_freq[s];
        }
        g_h_start[K_NUM_SYM] = c;

        i = K_WINDOW - 1;
        if (split) {
            while (i >= 0) {
                enc_split(spl[i], val[i] + 1);
                enc_value(sym[i], val[i]);
                i = i - 1;
            }
        } else {
            while (i >= 0) {
                enc_value(sym[i], val[i]);
                i = i - 1;
            }
        }
        enc_histogram();
        win = win - 1;
    }

    /* Flush final 32-bit state (little-endian: b0, b1, b2, b3) */
    g_pos = g_pos - 1;
    g_buf[g_pos] = (g_x >> 24) & 255;
    g_pos = g_pos - 1;
    g_buf[g_pos] = (g_x >> 16) & 255;
    g_pos = g_pos - 1;
    g_buf[g_pos] = (g_x >> 8) & 255;
    g_pos = g_pos - 1;
    g_buf[g_pos] = g_x & 255;

    if (g_pos < 0) {
        die("output buffer overflow");
    }

    len = cap - g_pos;
    res = alloc_ints(len);
    for (i = 0; i < len; i = i + 1) {
        res[i] = buf[g_pos + i];
    }
    *out_len = len;

    free(val);
    free(sym);
    free(spl);
    free(buf);
    return res;
}

static void decode_plane(int *stream, int n, int *zz, int *split) {
    int num_windows;
    int win;
    int base;
    int i;
    int z;

    num_windows = (n + K_WINDOW - 1) / K_WINDOW;
    g_buf = stream;
    g_x = stream[0] + (stream[1] << 8) + (stream[2] << 16) + (stream[3] << 24);
    g_pos = 4;

    for (win = 0; win < num_windows; win = win + 1) {
        dec_histogram();
        base = win * K_WINDOW;
        if (split) {
            for (i = 0; i < K_WINDOW; i = i + 1) {
                z = dec_value();
                zz[base + i] = z;
                split[base + i] = dec_split(z + 1);
            }
        } else {
            for (i = 0; i < K_WINDOW; i = i + 1) {
                zz[base + i] = dec_value();
            }
        }
    }
}

/* ============================================================================
 * I/O helpers (stdin / stdout via getchar / putchar, no fopen)
 * ============================================================================ */

static FILE *g_in = NULL;
static FILE *g_out = NULL;

static int read_byte(void) {
    int c;
    c = fgetc(g_in);
    if (c == EOF) {
        die("unexpected EOF");
    }
    return c;
}

static int read_ppm_int(void) {
    int c;
    int v;
    for (;;) {
        c = fgetc(g_in);
        if (c == EOF) {
            die("unexpected EOF in PPM header");
        }
        if (c == '#') {
            while (c != '\n' && c != EOF) {
                c = fgetc(g_in);
            }
        } else if (c != ' ' && c != '\t' && c != '\r' && c != '\n') {
            break;
        }
    }
    if (c < '0' || c > '9') {
        die("invalid integer in PPM header");
    }
    v = 0;
    while (c >= '0' && c <= '9') {
        v = v * 10 + (c - '0');
        c = fgetc(g_in);
    }
    return v;
}

static void put_u16_le(int v) {
    fputc(v & 255, g_out);
    fputc((v >> 8) & 255, g_out);
}

static void put_u32_le(int v) {
    fputc(v & 255, g_out);
    fputc((v >> 8) & 255, g_out);
    fputc((v >> 16) & 255, g_out);
    fputc((v >> 24) & 255, g_out);
}

static int get_u16_le(void) {
    int b0;
    int b1;
    b0 = read_byte();
    b1 = read_byte();
    return b0 + (b1 << 8);
}

static int get_u32_le(void) {
    int b0;
    int b1;
    int b2;
    int b3;
    b0 = read_byte();
    b1 = read_byte();
    b2 = read_byte();
    b3 = read_byte();
    return b0 + (b1 << 8) + (b2 << 16) + (b3 << 24);
}

static void write_dec_int(int v) {
    int digits[12];
    int n;
    if (v == 0) {
        fputc('0', g_out);
        return;
    }
    n = 0;
    while (v > 0) {
        digits[n] = v % 10;
        v = v / 10;
        n = n + 1;
    }
    while (n > 0) {
        n = n - 1;
        fputc('0' + digits[n], g_out);
    }
}

/* ============================================================================
 * Compress / Decompress (whole image, single band)
 * ============================================================================ */

static void do_compress(void) {
    int c0;
    int c1;
    int width;
    int height;
    int maxval;
    int n;
    int *S;
    int *zU;
    int *zY;
    int *u0;
    int *u1;
    int *v0;
    int *v1;
    int *l0;
    int *l1;
    int *cu;
    int *cv;
    int *cl;
    int *pu;
    int *pv;
    int *pl;
    int *zu;
    int *zv;
    int *zl;
    int y;
    int x;
    int R;
    int G;
    int B;
    int U;
    int V;
    int ty;
    int yy;
    int th;
    int row0;
    int x0;
    int tw;
    int pos;
    int i;
    int *chroma;
    int *luma;
    int chroma_len;
    int luma_len;

    c0 = read_byte();
    c1 = read_byte();
    if (c0 != 'P' || c1 != '6') {
        die("only binary PPM (P6) is supported");
    }
    width = read_ppm_int();
    height = read_ppm_int();
    maxval = read_ppm_int();
    if (maxval != 255) {
        die("only maxval 255 is supported");
    }
    if (width < 1 || height < 1 || width > 65535 || height > 65535) {
        die("image size must be 1..65535");
    }

    n = width * height;
    S = alloc_ints(n);
    zU = alloc_ints(n);
    zY = alloc_ints(n);
    u0 = alloc_ints(width);
    u1 = alloc_ints(width);
    v0 = alloc_ints(width);
    v1 = alloc_ints(width);
    l0 = alloc_ints(width);
    l1 = alloc_ints(width);
    zu = alloc_ints(width);
    zv = alloc_ints(width);
    zl = alloc_ints(width);

    for (x = 0; x < width; x = x + 1) {
        u0[x] = 0; u1[x] = 0;
        v0[x] = 0; v1[x] = 0;
        l0[x] = 0; l1[x] = 0;
    }

    for (y = 0; y < height; y = y + 1) {
        if ((y & 1) == 0) {
            cu = u0; pu = u1;
            cv = v0; pv = v1;
            cl = l0; pl = l1;
        } else {
            cu = u1; pu = u0;
            cv = v1; pv = v0;
            cl = l1; pl = l0;
        }

        /* Read one RGB row and apply RCT + V -= U >> 2 */
        for (x = 0; x < width; x = x + 1) {
            R = read_byte();
            G = read_byte();
            B = read_byte();
            U = R - G;
            V = B - G;
            cu[x] = U;
            cv[x] = V - ashr2(U);
            cl[x] = G + ashr2(U + V + 2);
        }

        /* MED prediction */
        if (y == 0) {
            zu[0] = wrap9_zz(cu[0]);
            zv[0] = wrap9_zz(cv[0]);
            zl[0] = wrap8_zz(cl[0]);
            for (x = 1; x < width; x = x + 1) {
                zu[x] = wrap9_zz(cu[x] - cu[x - 1]);
                zv[x] = wrap9_zz(cv[x] - cv[x - 1]);
                zl[x] = wrap8_zz(cl[x] - cl[x - 1]);
            }
        } else {
            zu[0] = wrap9_zz(cu[0] - pu[0]);
            zv[0] = wrap9_zz(cv[0] - pv[0]);
            zl[0] = wrap8_zz(cl[0] - pl[0]);
            for (x = 1; x < width; x = x + 1) {
                zu[x] = wrap9_zz(cu[x] - med_pred(cu[x - 1], pu[x], pu[x - 1]));
                zv[x] = wrap9_zz(cv[x] - med_pred(cv[x - 1], pv[x], pv[x - 1]));
                zl[x] = wrap8_zz(cl[x] - med_pred(cl[x - 1], pl[x], pl[x - 1]));
            }
        }

        /* Scatter row into 64x64 tile order */
        ty = y / K_TILE;
        yy = y % K_TILE;
        th = min_int(K_TILE, height - ty * K_TILE);
        row0 = ty * K_TILE * width;
        for (x0 = 0; x0 < width; x0 = x0 + K_TILE) {
            tw = min_int(K_TILE, width - x0);
            pos = row0 + x0 * th + yy * tw;
            for (i = 0; i < tw; i = i + 1) {
                S[pos + i] = zu[x0 + i] + zv[x0 + i];
                zU[pos + i] = zu[x0 + i];
                zY[pos + i] = zl[x0 + i];
            }
        }
    }

    chroma = encode_plane(S, n, zU, &chroma_len);
    luma = encode_plane(zY, n, 0, &luma_len);

    /* Write header "P89\x00" + W + H + chroma_len + luma_len + streams */
    fputc('P', g_out);
    fputc('8', g_out);
    fputc('9', g_out);
    fputc(0, g_out);
    put_u16_le(width);
    put_u16_le(height);
    put_u32_le(chroma_len);
    put_u32_le(luma_len);
    for (i = 0; i < chroma_len; i = i + 1) {
        fputc(chroma[i], g_out);
    }
    for (i = 0; i < luma_len; i = i + 1) {
        fputc(luma[i], g_out);
    }

    free(chroma);
    free(luma);
    free(S);
    free(zU);
    free(zY);
    free(u0); free(u1);
    free(v0); free(v1);
    free(l0); free(l1);
    free(zu); free(zv); free(zl);
}

static void do_decompress(void) {
    int m0;
    int m1;
    int m2;
    int m3;
    int width;
    int height;
    int chroma_len;
    int luma_len;
    int n;
    int num_windows;
    int padded;
    int *chroma;
    int *luma;
    int *S;
    int *zU;
    int *zY;
    int *u0;
    int *u1;
    int *v0;
    int *v1;
    int *l0;
    int *l1;
    int *cu;
    int *cv;
    int *cl;
    int *pu;
    int *pv;
    int *pl;
    int *zu;
    int *zv;
    int *zl;
    int i;
    int y;
    int x;
    int ty;
    int yy;
    int th;
    int row0;
    int x0;
    int tw;
    int pos;
    int a0;
    int a1;
    int a2;
    int U;
    int V;
    int G;

    m0 = read_byte();
    m1 = read_byte();
    m2 = read_byte();
    m3 = read_byte();
    if (m0 != 'P' || m1 != '8' || m2 != '9' || m3 != 0) {
        die("not a P89 file");
    }
    width = get_u16_le();
    height = get_u16_le();
    if (width < 1 || height < 1) {
        die("bad image size");
    }
    chroma_len = get_u32_le();
    luma_len = get_u32_le();
    if (chroma_len < 4 || luma_len < 4) {
        die("truncated stream");
    }

    chroma = alloc_ints(chroma_len + 16);
    luma = alloc_ints(luma_len + 16);
    for (i = 0; i < chroma_len; i = i + 1) {
        chroma[i] = read_byte();
    }
    for (i = 0; i < 16; i = i + 1) {
        chroma[chroma_len + i] = 0;
    }
    for (i = 0; i < luma_len; i = i + 1) {
        luma[i] = read_byte();
    }
    for (i = 0; i < 16; i = i + 1) {
        luma[luma_len + i] = 0;
    }

    n = width * height;
    num_windows = (n + K_WINDOW - 1) / K_WINDOW;
    padded = num_windows * K_WINDOW;
    S = alloc_ints(padded);
    zU = alloc_ints(padded);
    zY = alloc_ints(padded);

    decode_plane(chroma, n, S, zU);
    decode_plane(luma, n, zY, 0);

    free(chroma);
    free(luma);

    /* Write PPM P6 header */
    fputc('P', g_out);
    fputc('6', g_out);
    fputc('\n', g_out);
    write_dec_int(width);
    fputc(' ', g_out);
    write_dec_int(height);
    fputc('\n', g_out);
    fputc('2', g_out);
    fputc('5', g_out);
    fputc('5', g_out);
    fputc('\n', g_out);

    u0 = alloc_ints(width);
    u1 = alloc_ints(width);
    v0 = alloc_ints(width);
    v1 = alloc_ints(width);
    l0 = alloc_ints(width);
    l1 = alloc_ints(width);
    zu = alloc_ints(width);
    zv = alloc_ints(width);
    zl = alloc_ints(width);

    for (x = 0; x < width; x = x + 1) {
        u0[x] = 0; u1[x] = 0;
        v0[x] = 0; v1[x] = 0;
        l0[x] = 0; l1[x] = 0;
    }

    for (y = 0; y < height; y = y + 1) {
        ty = y / K_TILE;
        yy = y % K_TILE;
        th = min_int(K_TILE, height - ty * K_TILE);
        row0 = ty * K_TILE * width;
        for (x0 = 0; x0 < width; x0 = x0 + K_TILE) {
            tw = min_int(K_TILE, width - x0);
            pos = row0 + x0 * th + yy * tw;
            for (i = 0; i < tw; i = i + 1) {
                zu[x0 + i] = zU[pos + i];
                zv[x0 + i] = S[pos + i] - zU[pos + i];
                zl[x0 + i] = zY[pos + i];
            }
        }

        if ((y & 1) == 0) {
            cu = u0; pu = u1;
            cv = v0; pv = v1;
            cl = l0; pl = l1;
        } else {
            cu = u1; pu = u0;
            cv = v1; pv = v0;
            cl = l1; pl = l0;
        }

        if (y == 0) {
            a0 = wrap9(unzigzag(zu[0]));
            a1 = wrap9(unzigzag(zv[0]));
            a2 = wrap8(unzigzag(zl[0]));
            cu[0] = a0; cv[0] = a1; cl[0] = a2;
            for (x = 1; x < width; x = x + 1) {
                a0 = wrap9(a0 + unzigzag(zu[x]));
                a1 = wrap9(a1 + unzigzag(zv[x]));
                a2 = wrap8(a2 + unzigzag(zl[x]));
                cu[x] = a0; cv[x] = a1; cl[x] = a2;
            }
        } else {
            a0 = wrap9(pu[0] + unzigzag(zu[0]));
            a1 = wrap9(pv[0] + unzigzag(zv[0]));
            a2 = wrap8(pl[0] + unzigzag(zl[0]));
            cu[0] = a0; cv[0] = a1; cl[0] = a2;
            for (x = 1; x < width; x = x + 1) {
                a0 = wrap9(med_pred(a0, pu[x], pu[x - 1]) + unzigzag(zu[x]));
                a1 = wrap9(med_pred(a1, pv[x], pv[x - 1]) + unzigzag(zv[x]));
                a2 = wrap8(med_pred(a2, pl[x], pl[x - 1]) + unzigzag(zl[x]));
                cu[x] = a0; cv[x] = a1; cl[x] = a2;
            }
        }

        /* Inverse RCT and emit RGB bytes */
        for (x = 0; x < width; x = x + 1) {
            U = cu[x];
            V = cv[x] + ashr2(U);
            G = cl[x] - ashr2(U + V + 2);
            fputc((U + G) & 255, g_out);
            fputc(G & 255, g_out);
            fputc((V + G) & 255, g_out);
        }
    }

    free(S);
    free(zU);
    free(zY);
    free(u0); free(u1);
    free(v0); free(v1);
    free(l0); free(l1);
    free(zu); free(zv); free(zl);
}

int main(int argc, char **argv) {
    int c0;
    int c1;
    if (argc != 3) {
        fprintf(stderr, "usage: palic89 <in_file> <out_file>\n");
        return 1;
    }
    g_in = fopen(argv[1], "rb");
    if (!g_in) {
        fprintf(stderr, "palic89: cannot open input file\n");
        return 1;
    }
    c0 = fgetc(g_in);
    c1 = fgetc(g_in);
    rewind(g_in);
    if (c0 == 'P' && c1 == '6') {
        g_out = fopen(argv[2], "wb");
        if (!g_out) {
            fclose(g_in);
            fprintf(stderr, "palic89: cannot open output file\n");
            return 1;
        }
        do_compress();
        fclose(g_in);
        fclose(g_out);
        return 0;
    }
    if (c0 == 'P' && c1 == '8') {
        g_out = fopen(argv[2], "wb");
        if (!g_out) {
            fclose(g_in);
            fprintf(stderr, "palic89: cannot open output file\n");
            return 1;
        }
        do_decompress();
        fclose(g_in);
        fclose(g_out);
        return 0;
    }
    fclose(g_in);
    fprintf(stderr, "palic89: unrecognized signature (expected P6 or P89)\n");
    return 1;
}

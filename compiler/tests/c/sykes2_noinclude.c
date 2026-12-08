/* sykes2 (IOCCC 2006, Sykes) hand-ported to the otcc_py dialect:
   K&R main -> ANSI (recursion moved to clk() so argv does not shift the counter),
   7[a][b] -> b[a[7]], string literals via pointers,
   __TIME__ -> argv[1] ("HH:MM:SS") or a fixed time. */
char *T;
char *A = ">'txiZ^(~z?";
char *B = ";;;====~$::199";
int clk(int _){
    _^448&&clk(-~_);
    putchar(--_%64 ? 32 | (-~A[T[7-_/8%8]-48] >> B[_*2&8|_/64]/(_&2?1:8)%8 & 1) : 10);
    return 0;
}
int main(int argc, char **argv){
    T = argc > 1 ? argv[1] : "12:34:56";
    return clk(1);
}

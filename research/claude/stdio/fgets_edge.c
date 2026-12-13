#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    char b[8]; char big[300]; int n = 0, c;
    FILE *f;
    /* stdin: короткий буфер режет длинные строки; ungetc перед fgets */
    c = getchar(); if (c != EOF) ungetc(c, stdin);
    while (fgets(b, sizeof b, stdin)) { n++; printf("[%s|%d]", b, (int)strlen(b)); }
    printf("\nstdin lines=%d eof=%d\n", n, feof(stdin));
    f = fopen(argv[1], "r");
    while (fgets(big, sizeof big, f)) printf("{%d:%c}", (int)strlen(big), big[0]);
    printf("\nfile eof=%d\n", feof(f)); fclose(f);
    f = fopen(argv[1], "r"); c = fgetc(f); ungetc('Z', f);
    fgets(b, 2, f); printf("one=[%s] ", b); fgets(b, 1, f); fgets(b, sizeof b, f); printf("next=[%s]\n", b);
    fclose(f); return 0;
}

/* crt/libc.py: getc/putc, gets, fscanf from a file, %n %i %[^...], strtok_r, localtime/mktime (TZ=UTC), read/write */
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
int main(void) {
	char line[64], w[16], *save, *t, buf[16];
	int a, b, n, k, fd; FILE *f; struct tm tm; time_t tt; ssize_t r;
	putc('<', stdout); putc(getc(stdin), stdout); putc('>', stdout); putc('\n', stdout);
	gets(line); printf("gets[%s]\n", line);
	n = scanf("%i %i%n %[^\n]", &a, &b, &k, line);
	printf("n=%d a=%d b=%d k=%d rest=[%s]\n", n, a, b, k, line);
	f = fopen("/tmp/_cpyast_libc.txt", "w"); fprintf(f, "7 eight 9.5\n"); fclose(f);
	f = fopen("/tmp/_cpyast_libc.txt", "r"); { double d; n = fscanf(f, "%d %15s %lf", &a, w, &d); printf("fscanf n=%d %d %s %g\n", n, a, w, d); }
	n = fscanf(f, "%d", &a); printf("at eof n=%d\n", n); fclose(f);
	strcpy(line, "k1=v1&k2=v2&&k3");
	for (t = strtok_r(line, "&", &save); t; t = strtok_r(NULL, "&", &save)) printf("{%s}", t);
	printf("\n");
	memset(&tm, 0, sizeof tm); tm.tm_year = 124; tm.tm_mon = 1; tm.tm_mday = 30; tm.tm_hour = 12;
	tt = mktime(&tm);
	printf("mktime %ld -> %d-%02d-%02d wday %d yday %d\n", (long)tt, tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_wday, tm.tm_yday);
	printf("%s", ctime(&tt));
	fd = open("/tmp/_cpyast_libc.txt", O_RDONLY); r = read(fd, buf, 5); buf[r] = 0; close(fd);
	printf("read %ld [%s]\n", (long)r, buf);
	unlink("/tmp/_cpyast_libc.txt");
	printf("access %d\n", access("/tmp/_cpyast_libc.txt", F_OK));
	fflush(stdout);
	write(STDOUT_FILENO, "end\n", 4);
	return 0;
}

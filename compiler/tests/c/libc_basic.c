#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
int main(void) {
	int a, n; unsigned u; long l; double d; float f; char s[32], c, set[16];
	char buf[] = "alpha, beta;gamma  delta", *t;
	time_t t0 = 86400 * 365 + 3661; struct tm *tm; char out[64];
	n = scanf("%d %x %ld %lf %f %31s %c %15[a-z]", &a, &u, &l, &d, &f, s, &c, set);
	printf("n=%d a=%d u=%u l=%ld d=%g f=%g s=%s c=%c set=%s\n", n, a, u, l, d, f, s, c, set);
	n = scanf("%d", &a); printf("n=%d\n", n);
	for (t = strtok(buf, ", ;"); t; t = strtok(NULL, ", ;")) printf("[%s]", t);
	printf("\n%d %d %s\n", strcasecmp("HeLLo", "hello"), strncasecmp("abcX", "ABCy", 3), index("hello", 'l'));
	tm = gmtime(&t0);
	printf("%d-%02d-%02d %02d:%02d:%02d wday=%d yday=%d\n", tm->tm_year + 1900, tm->tm_mon + 1, tm->tm_mday,
	       tm->tm_hour, tm->tm_min, tm->tm_sec, tm->tm_wday, tm->tm_yday);
	strftime(out, sizeof out, "%Y/%m/%d %H:%M", tm); printf("%s|%s", out, asctime(tm));
	printf("buffered ");
	write(1, "raw\n", 4);
	printf("time ok: %d, clock ok: %d\n", time(NULL) > 1700000000, clock() >= 0);
	return 0;
}

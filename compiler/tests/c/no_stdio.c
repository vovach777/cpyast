/* Программа без stdio: сборка выбрасывает Stdio (tree-shaker), а run_main
 * обращался к нему без проверки и падал AttributeError. */
int main(void)
{
	unsigned short a = 5;
	return a == 5 ? 3 : 1;
}

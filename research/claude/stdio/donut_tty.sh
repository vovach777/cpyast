#!/bin/sh
# Анимация без fflush (IOCCC 2006 sloane, бесконечный цикл) должна идти на терминале:
# stdout на TTY буферизуется построчно, как в C. Через пайп -- блоками 64 КБ.
#   sh research/claude/stdio/donut_tty.sh <путь к репо otcc_py>
set -e
OTCC=${1:?usage: donut_tty.sh <otcc_py repo>}
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$HERE/../../..
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
sed 's/for(;A<0.1;/for(;;/' "$OTCC/research/claude/c89_probe/float/sloane_2frames.c" > "$W/donut.c"
python3 "$ROOT/compiler/cpyast.py" -O2 "$W/donut.c" -o "$W/d.py" 2>/dev/null
n=$(timeout 8 script -qfc "python3 $W/d.py" /dev/null 2>/dev/null | wc -c || true)
echo "tty, 8 s: $n B"; [ "$n" -gt 2000 ]

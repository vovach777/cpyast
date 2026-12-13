#!/bin/sh
# otcc_py.c, собранный cpyast, собирает сам себя; вывод сверяется с gcc-сборкой.
#   sh research/claude/otcc_selfhost/run.sh <путь к репо otcc_py> [флаги cpyast...]
set -e
OTCC=${1:?usage: run.sh <otcc_py repo> [cpyast flags]}; shift
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$HERE/../../..
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
cp "$OTCC/otcc_py.c" "$HERE/otcc_cpyast.c" "$W/"
gcc -O2 -w "$W/otcc_cpyast.c" -o "$W/ref" && "$W/ref" < "$W/otcc_py.c" > "$W/ref.py"
python3 "$ROOT/compiler/cpyast.py" "${@:--O2}" "$W/otcc_cpyast.c" -o "$W/otcc.py"
s=$(date +%s.%N); python3 "$W/otcc.py" < "$W/otcc_py.c" > "$W/out.py"; e=$(date +%s.%N)
cmp "$W/out.py" "$W/ref.py" && echo "SAME as gcc  $(wc -c < "$W/otcc.py") B  $(echo "$e - $s" | bc) s"

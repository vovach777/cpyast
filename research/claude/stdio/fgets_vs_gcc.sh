#!/bin/sh
# fgets: короткий буфер, длинные строки, ungetc, хвост без \n, пустой stdin,
# stdin из файла и из пайпа, файл fopen -- вывод против gcc.
#   sh research/claude/stdio/fgets_vs_gcc.sh [флаги cpyast...]
set -e
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$HERE/../../..
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
python3 -c "
import random; random.seed(5)
open('$W/in.txt','wb').write(b''.join(bytes(random.choice(b'abcdefgh') for _ in range(random.randint(0,20)))+b'\n' for _ in range(50))+b'tail-no-newline')
open('$W/f.txt','wb').write(b''.join(b'x'*random.randint(0,700)+b'\n' for _ in range(30))+b'end')"
gcc -O2 -w "$HERE/fgets_edge.c" -o "$W/g"
python3 "$ROOT/compiler/cpyast.py" "${@:--O2}" "$HERE/fgets_edge.c" -o "$W/c.py"
"$W/g" "$W/f.txt" < "$W/in.txt" > "$W/g1"; python3 "$W/c.py" "$W/f.txt" < "$W/in.txt" > "$W/c1"; cmp "$W/g1" "$W/c1"
cat "$W/in.txt" | python3 "$W/c.py" "$W/f.txt" > "$W/c2"; cmp "$W/g1" "$W/c2"
printf '' | "$W/g" "$W/f.txt" > "$W/g3"; printf '' | python3 "$W/c.py" "$W/f.txt" > "$W/c3"; cmp "$W/g3" "$W/c3"
echo "fgets: SAME as gcc (file, pipe, empty)"

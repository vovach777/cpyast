#!/bin/sh
# TinyCC (arm64 cross compiler, ONE_SOURCE) built by cpyast, checked against the same tcc built by gcc.
#   sh research/claude/tinycc/run.sh <tinycc checkout> [cpyast flags]
# 1. gcc builds arm64-tcc (make cross-arm64); 2. cpyast builds tcc.c into tcc_arm64.py;
# 3. both compile every tests/tests2/*.c (after gcc -E) and tcc.c itself to arm64 objects; cmp byte for byte.
set -e
TCC=$(cd "${1:?usage: run.sh <tinycc checkout> [cpyast flags]}" && pwd); shift
HERE=$(cd "$(dirname "$0")" && pwd); CPY=$HERE/../../../compiler/cpyast.py
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
D="-DTCC_TARGET_ARM64 -DONE_SOURCE=1 -DCONFIG_TCC_STATIC=1 -DCONFIG_TCC_SEMLOCK=0"
cd "$TCC"
[ -f config.h ] || ./configure >/dev/null
[ -x arm64-tcc ] || make -s cross-arm64 >/dev/null 2>&1
s=$(date +%s)
python3 "$CPY" "$@" $D '-D__attribute__(x)=' -I. '-DTCC_GITHASH="cpyast"' \
  '-DCONFIG_SYSROOT="/usr/aarch64-linux-gnu"' '-DCONFIG_TCC_CRTPREFIX="{R}/lib"' \
  '-DCONFIG_TCC_LIBPATHS="{R}/lib:{B}"' '-DCONFIG_TCC_SYSINCLUDEPATHS="{B}/include:{R}/include"' \
  '-DCONFIG_TCC_CROSSPREFIX="arm64-"' tcc.c -o "$W/tcc.py" 2>/dev/null
echo "cpyast: tcc.c -> $(wc -c < "$W/tcc.py") B of Python in $(( $(date +%s) - s )) s"
same=0; diff=0; both=0; bad=""
cd tests/tests2
for f in *.c; do
  b=${f%.c}
  gcc -E -P -w -I. -I../.. "$f" -o "$W/$b.i" 2>/dev/null || continue
  "$TCC/arm64-tcc" -nostdinc -c "$W/$b.i" -o "$W/$b.r.o" >/dev/null 2>&1 && rr=0 || rr=$?
  timeout 300 python3 "$W/tcc.py" -nostdinc -c "$W/$b.i" -o "$W/$b.p.o" >/dev/null 2>&1 && rp=0 || rp=$?
  if [ $rr -ne 0 ] && [ $rp -ne 0 ]; then both=$((both+1)); continue; fi
  if [ $rr -eq $rp ] && cmp -s "$W/$b.r.o" "$W/$b.p.o"; then same=$((same+1)); else diff=$((diff+1)); bad="$bad $b"; fi
done
echo "tests2: same=$same diff=$diff both_fail=$both${bad:+  diff:$bad}"
cd "$TCC"
gcc -E -P -w -D_Float32=float -D_Float64=double -D_Float32x=double '-D_Float64x=long double' \
  '-D_Float128=long double' $D -I. tcc.c -o "$W/self.i"
"$TCC/arm64-tcc" -nostdinc -w -c "$W/self.i" -o "$W/self.r.o"
s=$(date +%s); python3 "$W/tcc.py" -nostdinc -w -c "$W/self.i" -o "$W/self.p.o"; e=$(date +%s)
cmp -s "$W/self.r.o" "$W/self.p.o" && echo "self: tcc.c -> arm64 object identical ($(wc -c < "$W/self.p.o") B, $((e - s)) s)" || { echo "self: DIFFER"; exit 1; }

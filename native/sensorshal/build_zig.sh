#!/bin/sh
# Build sensors.default.so for the 32-bit (ARMv7) and 64-bit (aarch64) engines with Zig (no NDK needed).
# Usage: ZIG=/path/to/zig sh build_zig.sh
set -e
ZIG=${ZIG:-zig}
cd "$(dirname "$0")" || exit 1
ENG=../../app/src/main/assets/engines
COMMON=$ENG/common/sensors.default.so
OUT=${TMPDIR:-/tmp}/aemu-sensors-build-$$
mkdir -p "$OUT"
trap 'rm -rf "$OUT"' EXIT
W="-O2 -fPIC -shared -nostdlib -ffreestanding -fno-builtin -fvisibility=hidden -fno-stack-protector -Wl,--hash-style=sysv -Wl,-z,norelro -Wl,--build-id=none -Wl,-soname,sensors.default.so"
: > "$OUT/empty.c"
build_arch() { # target output
    tgt=$1; out=$2
    # An empty stub with SONAME libc.so only records DT_NEEDED libc.so; our symbols stay undefined and are
    # resolved by the bionic linker from the already loaded libc (Zig's Android target has no bionic sysroot).
    "$ZIG" cc --target="$tgt" -shared -nostdlib -Wl,-soname,libc.so -o "$OUT/libc-$tgt.so" "$OUT/empty.c"
    if [ "$tgt" = arm-linux-androideabi ]; then
        "$ZIG" cc --target="$tgt" -mcpu=cortex_a8 -mthumb $W \
            -Wl,--no-as-needed "$OUT/libc-$tgt.so" -o "$out" sensors_hal.c
    else
        "$ZIG" cc --target="$tgt" $W \
            -Wl,--no-as-needed "$OUT/libc-$tgt.so" -o "$out" sensors_hal.c
    fi
}
build_arch arm-linux-androideabi "$OUT/sensors32.so"
build_arch aarch64-linux-android "$OUT/sensors64.so"
mkdir -p "$(dirname "$COMMON")"
cp "$OUT/sensors32.so" "$COMMON"
n=0
for d in "$ENG"/n64-*/; do
  for rel in 'system#lib64#hw#sensors.default.so' 'vendor#lib64#hw#sensors.default.so'; do
    if [ -f "$d$rel" ]; then cp "$OUT/sensors64.so" "$d$rel"; n=$((n+1)); fi
  done
done
echo "built: $COMMON ($(wc -c < "$COMMON") bytes), n64 copies: $n ($(wc -c < "$OUT/sensors64.so") bytes)"

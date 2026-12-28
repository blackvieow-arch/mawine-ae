#!/bin/sh
# Build the desktop firmware importer (JVM port of app.aemu.importer + core TreeFixer).
# Usage: build.sh [PREFIX]   (default: linux/importer/out)
# Produces PREFIX/bin/mawine-import and PREFIX/importer/{mawine-import.jar,lib/,assets/}.
# Needs: JDK 17+ (java/jar), Kotlin 2.2 compiler in the Gradle cache (or KOTLINC_CP), python3,
# and the Gradle dependency jars (commons-compress, commons-io, commons-lang3, junrar, brotli, xz, json, slf4j).
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
PREFIX=${1:-"$HERE/out"}
if [ -z "${JAVA:-}" ]; then
  if [ -x /home/cat/retrodroid-deps/jdk21/bin/java ]; then JAVA=/home/cat/retrodroid-deps/jdk21/bin/java; else JAVA=java; fi
fi
if [ -z "${JAR:-}" ]; then
  case "$JAVA" in
    */*) JAR="$(dirname "$JAVA")/jar" ;;
    *) JAR=jar ;;
  esac
fi
GC=${GRADLE_CACHE:-"$HOME/.gradle/caches/modules-2/files-2.1"}

findjar() { # group-path artifact-prefix
  find "$GC/$1" -name "$2" ! -name '*-sources.jar' 2>/dev/null | sort | tail -1
}
KOTLINC=${KOTLINC_CP:-}
if [ -z "$KOTLINC" ]; then
  KOTLINC=$(cat "$HERE/kotlinc_cp.txt" 2>/dev/null || true)
fi
if [ -z "$KOTLINC" ]; then
  K=$(findjar org.jetbrains.kotlin/kotlin-compiler-embeddable 'kotlin-compiler-embeddable-2.2.21.jar')
  S=$(findjar org.jetbrains.kotlin/kotlin-stdlib 'kotlin-stdlib-2.2.21.jar')
  R=$(findjar org.jetbrains.kotlin/kotlin-reflect 'kotlin-reflect-2.2.10.jar')
  SR=$(findjar org.jetbrains.kotlin/kotlin-script-runtime 'kotlin-script-runtime-2.2.21.jar')
  D=$(findjar org.jetbrains.kotlin/kotlin-daemon-embeddable 'kotlin-daemon-embeddable-2.2.21.jar')
  C=$(findjar org.jetbrains.kotlinx/kotlinx-coroutines-core-jvm 'kotlinx-coroutines-core-jvm-1.8.0.jar')
  A=$(findjar org.jetbrains/annotations 'annotations-23.0.0.jar')
  KOTLINC="$K:$S:$R:$SR:$D:$C:$A"
fi
STD=$(findjar org.jetbrains.kotlin/kotlin-stdlib 'kotlin-stdlib-2.2.21.jar')
CC=$(findjar org.apache.commons/commons-compress 'commons-compress-1.28.0.jar')
CIO=$(findjar commons-io/commons-io 'commons-io-2.*.jar')
L3=$(findjar org.apache.commons/commons-lang3 'commons-lang3-3.18.0.jar')
JUN=$(findjar com.github.junrar/junrar 'junrar-7.5.5.jar')
BR=$(findjar org.brotli/dec 'dec-*.jar')
XZ=$(findjar org.tukaani/xz 'xz-*.jar')
SLF=$(findjar org.slf4j/slf4j-api 'slf4j-api-*.jar')
JSON=${JSON_JAR:-"$HERE/lib/json-20240303.jar"}
[ -f "$JSON" ] || { mkdir -p "$HERE/lib"; curl -fsSL -o "$JSON" https://repo1.maven.org/maven2/org/json/json/20240303/json-20240303.jar; }
LIB="$STD:$CC:$CIO:$L3:$JUN:$BR:$XZ:$SLF:$JSON"

BUILD=$(mktemp -d "${TMPDIR:-/tmp}/mawine-import-build.XXXXXX")
trap 'rm -rf "$BUILD"' EXIT INT TERM
mkdir -p "$BUILD/classes"
# explicit source list (shell globs are awkward with nested dirs)
SRC="$HERE/src/android/content/AndroidContent.kt
$HERE/src/android/net/Uri.kt
$HERE/src/android/os/AndroidOs.kt
$HERE/src/android/system/AndroidSystem.kt
$HERE/src/android/util/Log.kt
$HERE/src/android/database/sqlite/SQLiteDatabase.kt
$HERE/src/app/aemu/core/Shims.kt
$HERE/src/app/aemu/desktop/Main.kt
$ROOT/app/src/main/java/app/aemu/importer/Analyzer.kt
$ROOT/app/src/main/java/app/aemu/importer/BootImage.kt
$ROOT/app/src/main/java/app/aemu/importer/ErofsImage.kt
$ROOT/app/src/main/java/app/aemu/importer/Ext4Reader.kt
$ROOT/app/src/main/java/app/aemu/importer/Formats.kt
$ROOT/app/src/main/java/app/aemu/importer/Importer.kt
$ROOT/app/src/main/java/app/aemu/importer/SparseSource.kt
$ROOT/app/src/main/java/app/aemu/importer/StorageList.kt
$ROOT/app/src/main/java/app/aemu/importer/TransferList.kt
$ROOT/app/src/main/java/app/aemu/core/TreeFixer.kt
$ROOT/app/src/main/java/app/aemu/core/GuestImage.kt
$ROOT/app/src/main/java/app/aemu/core/ImageStore.kt
$ROOT/app/src/main/java/app/aemu/core/InitPlan.kt
$ROOT/app/src/main/java/app/aemu/core/PropArea.kt
$ROOT/app/src/main/java/app/aemu/core/RecoveryImage.kt
$ROOT/app/src/main/java/app/aemu/core/Engine.kt
$ROOT/app/src/main/java/app/aemu/core/EngineAssets.kt
$ROOT/app/src/main/java/app/aemu/core/Kernel64.kt
$ROOT/app/src/main/java/app/aemu/core/ApexUnpacker.kt
$ROOT/app/src/main/java/app/aemu/core/ElfPatch.kt"
# shellcheck disable=SC2086
"$JAVA" -Xmx2g -cp "$KOTLINC" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
  -no-stdlib -no-reflect -jvm-target 17 -classpath "$LIB" -d "$BUILD/classes" $SRC
"$JAR" cf "$BUILD/mawine-import.jar" -C "$BUILD/classes" .

rm -rf "$PREFIX/importer/lib" "$PREFIX/importer/assets"
mkdir -p "$PREFIX/bin" "$PREFIX/importer/lib" "$PREFIX/importer/assets/blobs"
cp "$BUILD/mawine-import.jar" "$PREFIX/importer/"
for j in "$STD" "$CC" "$CIO" "$L3" "$JUN" "$BR" "$XZ" "$SLF" "$JSON"; do cp "$j" "$PREFIX/importer/lib/"; done
python3 - "$ROOT/app/src/main/assets" "$PREFIX/importer/assets" <<'PY'
import hashlib, os, shutil, sys
src, out = sys.argv[1], sys.argv[2]
lines = []
for d in ("engines/common", "engines/gb", "engines/kk", "engines/n64-gl", "engines/n64-37", "engines/n64-37-gsi", "engines/n64-37-own"):
    for root, _, files in os.walk(os.path.join(src, d)):
        for n in sorted(files):
            p = os.path.join(root, n)
            rel = os.path.relpath(p, src).replace(os.sep, "/")
            h = hashlib.sha1(open(p, "rb").read()).hexdigest()
            shutil.copyfile(p, os.path.join(out, "blobs", h))
            lines.append(f"{rel}\t{h}\t{os.path.getsize(p)}\n")
open(os.path.join(out, "engines.idx"), "w").writelines(lines)
PY
cat > "$PREFIX/bin/mawine-import" <<'SH'
#!/bin/sh
DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
JAVA="${MAWINE_JAVA:-}"
if [ -z "$JAVA" ]; then
  if [ -x /home/cat/retrodroid-deps/jdk21/bin/java ]; then JAVA=/home/cat/retrodroid-deps/jdk21/bin/java; else JAVA=java; fi
fi
exec "$JAVA" -Xmx2g -cp "$DIR/importer/mawine-import.jar:$DIR/importer/lib/*" app.aemu.desktop.MainKt --assets "$DIR/importer/assets" "$@"
SH
chmod +x "$PREFIX/bin/mawine-import"
echo "built: $PREFIX/bin/mawine-import + $PREFIX/importer ($(du -sh "$PREFIX/importer" | cut -f1))"

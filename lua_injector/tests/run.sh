#!/usr/bin/env bash
# End-to-end loader regression loop: builds TestHost against the locally
# installed game's lua51.dll, injects under a throwaway wine prefix, and asserts
# the payload ran exactly once. Needs a Mini World install; excluded from CI.
set -euo pipefail

usage() {
    cat <<'EOF'
usage: run.sh [--check-only] [--keep]

  --check-only   resolve the game's lua51.dll, print it, and exit
  --keep         keep the temporary build dir and wine prefix

env:
  MWRC_LUA51_DLL          explicit path to the x64 client's lua51.dll
  MWRC_GAME_SEARCH_ROOTS  colon-separated dirs to search (default:
                          ~/miniworld:/run/media/$USER/miniworld;
                          setting it replaces the default, so an empty dir
                          simulates a machine without the game)
  TMPDIR                  where the build tree and wine prefix are created
EOF
}

CHECK_ONLY=0
KEEP=0
for arg in "$@"; do
    case "$arg" in
        --check-only) CHECK_ONLY=1 ;;
        --keep) KEEP=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'error: unknown argument: %s\n' "$arg" >&2; usage >&2; exit 64 ;;
    esac
done

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
INJECTOR_DIR=$(cd "$HERE/.." && pwd)
REPO_ROOT=$(cd "$INJECTOR_DIR/.." && pwd)
TMPROOT=${TMPDIR:-/tmp}
NOT_FOUND='game lua51.dll not found; install Mini World or set MWRC_LUA51_DLL'

step() { printf '==> %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

pe_machine() {
    python3 - "$1" <<'PY'
import struct, sys
try:
    with open(sys.argv[1], "rb") as handle:
        head = handle.read(1024)
    pe = struct.unpack_from("<I", head, 0x3C)[0]
    if head[pe:pe + 4] != b"PE\0\0":
        sys.exit(1)
    print("%#06x" % struct.unpack_from("<H", head, pe + 4)[0])
except (OSError, struct.error, IndexError):
    sys.exit(1)
PY
}

is_x64() { [ "$(pe_machine "$1" 2>/dev/null || true)" = "0x8664" ]; }

# Prints the resolved DLL, or returns 1. An explicit override is authoritative.
resolve_lua51() {
    local candidate roots root
    if [ -n "${MWRC_LUA51_DLL:-}" ]; then
        [ -f "$MWRC_LUA51_DLL" ] || return 1
        if ! is_x64 "$MWRC_LUA51_DLL"; then
            printf 'error: %s is not an x86-64 lua51.dll; the 32-bit build cannot host the loader\n' \
                "$MWRC_LUA51_DLL" >&2
            return 3
        fi
        printf '%s\n' "$MWRC_LUA51_DLL"
        return 0
    fi
    for candidate in \
        "$TMPROOT/mwrc-161/lua51.dll" \
        "${STEAM_COMPAT_INSTALL_PATH:-/nonexistent}/lua51.dll"; do
        if [ -f "$candidate" ] && is_x64 "$candidate"; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    IFS=':' read -r -a roots <<<"${MWRC_GAME_SEARCH_ROOTS:-$HOME/miniworld:/run/media/$USER/miniworld}"
    for root in "${roots[@]}"; do
        [ -d "$root" ] || continue
        while IFS= read -r candidate; do
            if is_x64 "$candidate"; then
                printf '%s\n' "$candidate"
                return 0
            fi
        done < <(find "$root" -maxdepth 6 -name lua51.dll -type f 2>/dev/null | sort)
    done
    return 1
}

game_dll=$(resolve_lua51) || {
    status=$?
    [ "$status" -eq 3 ] && exit 2
    printf '%s\n' "$NOT_FOUND" >&2
    exit 2
}

if [ "$CHECK_ONLY" -eq 1 ]; then
    printf '%s\n' "$game_dll"
    exit 0
fi

for tool in cmake python3 x86_64-w64-mingw32-dlltool x86_64-w64-mingw32-gcc wine wineboot wineserver; do
    command -v "$tool" >/dev/null 2>&1 || fail "missing tool: $tool"
done

MINGW_BIN=$(
    for dir in \
        "$(dirname "$(x86_64-w64-mingw32-gcc -print-prog-name=ld 2>/dev/null || echo /nonexistent)")" \
        /usr/x86_64-w64-mingw32/bin \
        "$(dirname "$(command -v x86_64-w64-mingw32-gcc)")/../x86_64-w64-mingw32/bin"; do
        if [ -f "$dir/libgcc_s_seh-1.dll" ]; then
            cd "$dir" && pwd
            break
        fi
    done
)
MINGW_RUNTIME="libgcc_s_seh-1.dll libstdc++-6.dll libwinpthread-1.dll"
[ -n "$MINGW_BIN" ] || fail "cannot locate the x86_64 mingw runtime DLLs"
for dll in $MINGW_RUNTIME; do
    [ -f "$MINGW_BIN/$dll" ] || fail "missing mingw runtime: $MINGW_BIN/$dll"
done

WORK=$(mktemp -d "$TMPROOT/mwrc-injector-XXXXXX")
RUN=$WORK/run
BUILD=$WORK/build
PREFIX=$WORK/prefix
HOST_PID=
HOST_WINPID=

cleanup() {
    local status=$?
    [ -n "$HOST_PID" ] && kill "$HOST_PID" 2>/dev/null || true
    if [ -d "$PREFIX" ]; then
        WINEPREFIX=$PREFIX WINEDEBUG=-all wineserver -k 2>/dev/null || true
    fi
    if [ "$KEEP" -eq 1 ]; then
        printf 'kept: %s\n' "$WORK"
    else
        rm -rf "$WORK"
    fi
    exit "$status"
}
trap cleanup EXIT INT TERM

count_of() {
    local pattern=$1 file=$2
    [ -f "$file" ] || { printf '0\n'; return 0; }
    tr -d '\r' <"$file" | grep -cE -- "$pattern" 2>/dev/null || true
}

expect_once() {
    local what=$1 pattern=$2 file=$3 n
    n=$(count_of "$pattern" "$file")
    [ "$n" = "1" ] || fail "$what: expected exactly 1 match for /$pattern/ in ${file#"$WORK"/}, found $n"
    step "ok: $what (1 match)"
}

expect_contains() {
    local what=$1 pattern=$2 file=$3
    tr -d '\r' <"$file" | grep -qE -- "$pattern" || fail "$what: /$pattern/ missing from ${file#"$WORK"/}"
    step "ok: $what"
}

step "game lua51.dll: $game_dll"
mkdir -p "$RUN"

step "generating implib from $game_dll"
python3 "$INJECTOR_DIR/scripts/gen_implib.py" "$game_dll" "$WORK/lua51.def"
x86_64-w64-mingw32-dlltool -d "$WORK/lua51.def" -l "$WORK/liblua51.a" -m i386:x86-64
[ -s "$WORK/liblua51.a" ] || fail "dlltool produced no implib"

step "configuring + building (TestHost on)"
cmake -S "$INJECTOR_DIR" -B "$BUILD" \
    -DCMAKE_TOOLCHAIN_FILE="$INJECTOR_DIR/toolchain-mingw64.cmake" \
    -DMWRC_BUILD_TEST_HOST=ON \
    -DMWRC_LUA51_IMPLIB="$WORK/liblua51.a" >"$WORK/cmake.log" 2>&1 ||
    { tail -n 40 "$WORK/cmake.log" >&2; fail "cmake configure failed"; }
cmake --build "$BUILD" -j"$(nproc)" >"$WORK/build.log" 2>&1 ||
    { tail -n 40 "$WORK/build.log" >&2; fail "build failed"; }

cp "$BUILD/TestHost.exe" "$BUILD/Injector.exe" "$BUILD/MwrcLoader.dll" "$RUN/"
cp "$game_dll" "$RUN/lua51.dll"
for dll in $MINGW_RUNTIME; do cp "$MINGW_BIN/$dll" "$RUN/"; done
cp "$HERE/host_setup.lua" "$HERE/host_tick.lua" "$RUN/"

step "booting dedicated wine prefix under $WORK"
export WINEPREFIX=$PREFIX
export WINEDEBUG=-all
timeout 300 wineboot -i >"$WORK/wineboot.log" 2>&1 || fail "wineboot -i failed (see $WORK/wineboot.log)"

start_host() {
    rm -f "$RUN/mwrc_loader.log" "$RUN/host.log"
    ( cd "$RUN" && timeout 60 wine TestHost.exe host_setup.lua host_tick.lua >host.log 2>&1 ) &
    HOST_PID=$!
    HOST_WINPID=
    local waited=0
    while [ "$waited" -lt 30 ]; do
        if grep -q 'host ready' "$RUN/host.log" 2>/dev/null; then
            HOST_WINPID=$(sed -n 's/^host ready, pid \([0-9][0-9]*\).*/\1/p' "$RUN/host.log" | head -n 1)
            [ -n "$HOST_WINPID" ] || fail "TestHost printed no pid (see $RUN/host.log)"
            return 0
        fi
        sleep 0.5
        waited=$((waited + 1))
    done
    fail "TestHost never printed 'host ready' (see $RUN/host.log)"
}

stop_host() {
    wait "$HOST_PID" 2>/dev/null || true
    HOST_PID=
}

inject() {
    cp "$1" "$RUN/inject.lua"
    shift
    ( cd "$RUN" && timeout 120 wine Injector.exe TestHost.exe MwrcLoader.dll --wait-ms 20000 "$@" ) \
        >"$WORK/inject.log" 2>&1 || { cat "$WORK/inject.log" >&2; fail "Injector.exe failed"; }
}

inject_by_pid() {
    cp "$1" "$RUN/inject.lua"
    shift
    ( cd "$RUN" && timeout 120 wine Injector.exe --pid "$HOST_WINPID" --wait-ms 20000 "$@" ) \
        >"$WORK/inject.log" 2>&1 || { cat "$WORK/inject.log" >&2; fail "Injector.exe --pid failed"; }
}

step "scenario 1/2: payload_count.lua runs exactly once"
start_host
inject "$HERE/payload_count.lua"
stop_host
[ -f "$RUN/mwrc_loader.log" ] || fail "loader wrote no log"
[ -f "$RUN/host.log" ] || fail "TestHost wrote no log"
expect_once "replay guard: payload run #1" '^\[sendprint\] payload run #1$' "$RUN/host.log"
expect_once "replay guard: one payload run line total" '^\[sendprint\] payload run #' "$RUN/host.log"
expect_once "loader reported success" '^\[payload\] payload ok$' "$RUN/mwrc_loader.log"
expect_once "loader scheduled the payload once" '^\[payload\] payload ran on a threadpool worker$' "$RUN/mwrc_loader.log"

step "scenario 2/2: payload_config.lua uses --pid and sees MWRC_CONFIG"
rm -f "$RUN/payload_cfg.out"
start_host
inject_by_pid "$HERE/payload_config.lua" --port 11461 --token abcd1234
grep -q "pid $HOST_WINPID" "$WORK/inject.log" || fail "--pid did not select the host (see inject.log)"
step "ok: --pid selected the host (pid $HOST_WINPID)"
stop_host
expect_once "loader reported success" '^\[payload\] payload ok$' "$RUN/mwrc_loader.log"
[ -f "$RUN/payload_cfg.out" ] || fail "payload_config.lua wrote no result file"
RESULT=$RUN/payload_cfg.out
expect_contains "MWRC_CONFIG is a table in the game VM" '^config_type=table$' "$RESULT"
expect_contains "injected host reached the payload" '^host=127\.0\.0\.1$' "$RESULT"
expect_contains "injected port reached the payload" '^port=11461$' "$RESULT"
expect_contains "protocol reaches the payload" '^protocol=1$' "$RESULT"
expect_contains "injected token reached the payload" '^token_len=8$' "$RESULT"
expect_contains "MWRC.loadstring is published" '^loader=MWRC\.loadstring$' "$RESULT"
expect_contains "MWRC.loadstring compiles code" '^compiled=true/42$' "$RESULT"
expect_contains "a missing compiler is reported" '^missing_loader=missing$' "$RESULT"
expect_contains "a missing compiler does not crash the payload" '^missing_compile=reported: ' "$RESULT"
expect_contains "the compiler is restored after the check" '^restored=true$' "$RESULT"
expect_contains "payload_config.lua finished" '^payload_config ok$' "$RESULT"

step "PASS: loader ran the payload once and the config payload reported correctly"

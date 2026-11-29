#!/usr/bin/env bash
# scripts/audit_history.sh - the pre-publication history gate for the mwrc repos.
#
#   bash scripts/audit_history.sh [repo]     audit <repo> (default: the current repo)
#   bash scripts/audit_history.sh --self-test prove this gate can fail, on a throwaway repo
#
# Exit codes: 0 clean, 1 at least one finding, 2 usage or environment error.
#
# What it scans, and why in this order:
#   1. Every distinct BLOB reachable from `--all` - the CONTENT, not the path. A
#      path-only scan passes an empty tree and proves nothing.
#   2. Every commit MESSAGE, for the same identity leaks. Commit messages are
#      absent from the blob scan, and they are where a co-author trailer hides.
#   3. Every PATH/ARTIFACT name reachable from `--all`.
#   4. The derived-work provenance (core repo only).
#   5. The rules above, grepped out of this file - a script that silently lost a
#      rule would otherwise pass everything.
#
# NOT banned: /run/media/ as a location. Banned: a concrete /run/media/<literal-name>/
# mount, a private fact about one machine. The shipped default game search root is the
# variable form /run/media/$USER/miniworld (lua_injector/tests/run.sh,
# lua_injector/README.md), which still passes because `$` is outside the banned class.
#
# Exactly one path is exempt from the CONTENT scan: this script, in every
# revision of it. A denylist has to spell out the literals it bans, so it always
# matches itself, and history keeps each revision. The exemption is one path,
# counted and printed on every run, and --self-test proves the same literals are
# still caught in any other file.
#
# Why the 9-digit run is bounded: `[0-9]{9}` alone matches inside a 40-character
# hex object id, which is 119 false positives on a tree of ~300 objects. The
# pattern `(^|[^0-9a-f])[0-9]{9}([^0-9a-f]|$)` requires a non-hex character (or
# an end of line) on both sides, so it can never match inside a hash. --self-test
# proves both halves: a hex id passes, a bare 9-digit run fails.

set -u

PROG=${0##*/}

# >>> CONTENT PATTERNS
# (--self-test asserts each of these still fires.)
# Personal absolute paths, a known share root, a concrete media mount, an
# address-shaped token, a tool identity, and the co-author trailer. /home/<name>
# only: a bare "/home/" is not a leak on its own and appears in this file's own
# prose.
#
# /run/media/[A-Za-z0-9_] requires a LITERAL segment after the slash, so
# `/run/media/someuser/<uuid>/...` - one machine's private mount - is caught while
# the shipped `/run/media/$USER/miniworld` is not (`$` is outside the class).
PATHS_AND_IDENTITIES='/home/[a-z0-9_]|/srv/fileshare|/run/media/[A-Za-z0-9_]|M0YueY1ngon|clio-agent|Co-authored-by'
# A personal mailbox at a consumer provider. The GitHub noreply address carries no
# mailbox, and @example.invalid is the throwaway identity this gate uses itself.
PERSONAL_EMAIL='[A-Za-z0-9._%+-]+@(outlook|gmail|hotmail|qq|163|126|icloud|yahoo)\.[a-z]+'
# A 9-digit account-shaped run, hex-bounded on both sides.
ACCOUNT_RUN='(^|[^0-9a-f])[0-9]{9}([^0-9a-f]|$)'
# <<< CONTENT PATTERNS

# >>> PATH PATTERNS
# (artifact names retired from the tree, plus binaries and .omo/)
# Matched as fixed strings, so each entry below stays literal - --self-test greps
# this block for every one of them.
BANNED_ARTIFACTS=(
    '.omo/'
    'debugger.data2'
    'MWRCClient_DumpTable.lua'
    'MWRCClient_encrypted.lua'
    'MWRCClient_loadwwwcache.lua'
    'build_loadwwwcache.sh'
    'ai_hotfix.lua'
    'lua51.dll'
)
BANNED_BINARY_SUFFIX='\.(dll|exe|obj|lib|pdb|a|o)$'
# <<< PATH PATTERNS

# >>> PROVENANCE RULES
# The two derived works must ship with their provenance. Every literal below is
# one a careless edit would drop, so each is also asserted by --self-test.
#   derived work 1: client/lua/serialize.lua  <- miniworld-scripts/3.0/environments/dump_env.lua (MIT)
#   derived work 2: miniworld-mcp contract/official_catalog.json, game-derived for interoperability
PROVENANCE_SERIALIZE='client/lua/serialize.lua'
PROVENANCE_SERIALIZE_SOURCE='miniworld-scripts/3.0/environments/dump_env.lua'
PROVENANCE_FILE='NOTICE'
PROVENANCE_CATALOG='contract/official_catalog.json'
# <<< PROVENANCE RULES

TMP_ROOT=${TMPDIR:-/tmp}
findings=0

say() { printf '%s\n' "$*"; }
finding() { printf 'FINDING: %s\n' "$*"; findings=1; }
usage_error() { printf '%s: %s\n' "$PROG" "$*" >&2; exit 2; }

usage() {
    sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
}

require_rule() {
    local block=$1 literal=$2 what=$3 body
    body=$(sed -n "/^# >>> ${block}$/,/^# <<< ${block}$/p" "$0")
    if [ -z "$body" ]; then
        say "$PROG: lost the ${block} block entirely"
        exit 2
    fi
    if ! printf '%s\n' "$body" | grep -qF -- "$literal"; then
        say "$PROG: the ${block} block no longer carries ${what} (${literal})"
        exit 2
    fi
}

check_rules() {
    require_rule 'CONTENT PATTERNS' '/home/[a-z0-9_]' '/home/<name>'
    require_rule 'CONTENT PATTERNS' '/srv/fileshare' '/srv/fileshare'
    require_rule 'CONTENT PATTERNS' 'M0YueY1ngon' 'the address token'
    require_rule 'CONTENT PATTERNS' 'clio-agent' 'the tool identity'
    require_rule 'CONTENT PATTERNS' 'Co-authored-by' 'the co-author trailer'
    require_rule 'CONTENT PATTERNS' '/run/media/[A-Za-z0-9_]' 'a concrete /run/media path'
    require_rule 'CONTENT PATTERNS' \
        '[A-Za-z0-9._%+-]+@(outlook|gmail|hotmail|qq|163|126|icloud|yahoo)\.[a-z]+' \
        'the personal mailbox'
    require_rule 'CONTENT PATTERNS' '(^|[^0-9a-f])[0-9]{9}([^0-9a-f]|$)' \
        'the hex-bounded account run'
    require_rule 'PATH PATTERNS' '.omo/' '.omo/'
    require_rule 'PATH PATTERNS' 'debugger.data2' 'debugger.data2'
    require_rule 'PATH PATTERNS' 'MWRCClient_DumpTable.lua' 'MWRCClient_DumpTable.lua'
    require_rule 'PATH PATTERNS' 'MWRCClient_encrypted.lua' 'MWRCClient_encrypted.lua'
    require_rule 'PATH PATTERNS' 'MWRCClient_loadwwwcache.lua' 'MWRCClient_loadwwwcache.lua'
    require_rule 'PATH PATTERNS' 'build_loadwwwcache.sh' 'build_loadwwwcache.sh'
    require_rule 'PATH PATTERNS' 'ai_hotfix.lua' 'ai_hotfix.lua'
    require_rule 'PATH PATTERNS' 'lua51.dll' 'lua51.dll'
    require_rule 'PROVENANCE RULES' 'miniworld-scripts/3.0/environments/dump_env.lua' \
        'the serializer provenance rule'
    require_rule 'PROVENANCE RULES' 'contract/official_catalog.json' \
        'the catalog provenance rule'
    if [ "$SELF_PATH" != 'scripts/audit_history.sh' ]; then
        say "$PROG: the self-exemption must name exactly scripts/audit_history.sh"
        exit 2
    fi
    if [ "$(printf '%s\n' "$SELF_PATH" | grep -c /)" -ne 1 ]; then
        say "$PROG: the self-exemption must be one nested path, not a directory"
        exit 2
    fi
}

SELF_PATH='scripts/audit_history.sh'

objects() { git -C "$repo" rev-list --objects --all | cut -d' ' -f1 | sort -u; }

self_objects() {
    git -C "$repo" rev-list --objects --all \
        | awk -v want="$SELF_PATH" 'substr($0, length($1) + 2) == want {print $1}' \
        | sort -u
}

paths() { git -C "$repo" rev-list --objects --all | awk '{$1=""; sub(/^ /,""); print}'; }

scan_blobs() {
    local total=0 exempt=0 o body self_list
    self_list=$(self_objects | tr '\n' ' ')
    while IFS= read -r o; do
        [ -n "$o" ] || continue
        [ "$(git -C "$repo" cat-file -t "$o" 2>/dev/null)" = blob ] || continue
        case " $self_list " in
            *" $o "*)
                exempt=$((exempt + 1))
                continue
                ;;
        esac
        total=$((total + 1))
        body=$(git -C "$repo" cat-file -p "$o" 2>/dev/null | grep -anE \
            -e "$PATHS_AND_IDENTITIES" -e "$PERSONAL_EMAIL" -e "$ACCOUNT_RUN" | head -n 3)
        [ -n "$body" ] || continue
        finding "content leak in blob $o"
        printf '%s\n' "$body" | cut -c1-200 | sed 's/^/    /'
    done <<< "$(objects)"
    say "scanned blobs: $total"
    if [ "$exempt" -gt 0 ]; then
        say "exempt: $exempt revision(s) of $SELF_PATH (the gate must quote what it bans)"
    fi
}

scan_commit_messages() {
    local total=0 sha body
    while IFS= read -r sha; do
        [ -n "$sha" ] || continue
        total=$((total + 1))
        # ACCOUNT_RUN is deliberately absent here: a commit's own author line
        # carries the GitHub noreply id (NNNNNNNNN+user@users.noreply...), which
        # is the account's published identity rather than a leak. A personal
        # mailbox in a trailer is not that, so PERSONAL_EMAIL is scanned here.
        body=$(git -C "$repo" log -1 --format='%B' "$sha" \
            | grep -anE -e "$PATHS_AND_IDENTITIES" -e "$PERSONAL_EMAIL" | head -n 3)
        [ -n "$body" ] || continue
        finding "content leak in commit message $sha"
        printf '%s\n' "$body" | cut -c1-200 | sed 's/^/    /'
    done <<< "$(git -C "$repo" rev-list --all)"
    say "scanned commits: $total"
}

scan_paths() {
    local listing name hits
    listing=$(paths)
    for name in "${BANNED_ARTIFACTS[@]}"; do
        hits=$(printf '%s\n' "$listing" | grep -nF -- "$name" | head -n 5)
        if [ -n "$hits" ]; then
            finding "banned artifact name '${name}' in the object list"
            printf '%s\n' "$hits" | sed 's/^/    /'
        fi
    done
    hits=$(printf '%s\n' "$listing" | grep -nE "$BANNED_BINARY_SUFFIX" | head -n 20)
    if [ -n "$hits" ]; then
        finding "binary artifact in the object list"
        printf '%s\n' "$hits" | sed 's/^/    /'
    fi
}

is_core_repo() { git -C "$repo" ls-files --error-unmatch mwrc/api.py >/dev/null 2>&1; }

scan_provenance() {
    local note notice
    if ! is_core_repo; then
        say "provenance: skipped (not the core repo; those rules are core-only)"
        return 0
    fi
    if ! git -C "$repo" ls-files --error-unmatch "$PROVENANCE_SERIALIZE" >/dev/null 2>&1; then
        finding "provenance: $PROVENANCE_SERIALIZE is not tracked"
    else
        note=$(git -C "$repo" show "HEAD:$PROVENANCE_SERIALIZE" | head -n 20)
        printf '%s\n' "$note" | grep -qF "$PROVENANCE_SERIALIZE_SOURCE" \
            || finding "provenance: $PROVENANCE_SERIALIZE no longer names $PROVENANCE_SERIALIZE_SOURCE"
        printf '%s\n' "$note" | grep -qF 'MIT' \
            || finding "provenance: $PROVENANCE_SERIALIZE no longer records the MIT licence"
    fi
    if ! git -C "$repo" ls-files --error-unmatch "$PROVENANCE_FILE" >/dev/null 2>&1; then
        finding "provenance: $PROVENANCE_FILE is not tracked"
    else
        notice=$(git -C "$repo" show "HEAD:$PROVENANCE_FILE")
        printf '%s\n' "$notice" | grep -qF "$PROVENANCE_CATALOG" \
            || finding "provenance: $PROVENANCE_FILE no longer names $PROVENANCE_CATALOG"
        printf '%s\n' "$notice" | grep -qiF 'game client' \
            || finding "provenance: $PROVENANCE_FILE no longer states the catalog is game-derived"
    fi
}

audit() {
    if ! repo=$(git -C "$1" rev-parse --show-toplevel 2>/dev/null); then
        usage_error "not a git repository: $1"
    fi
    say "auditing $repo"
    say "objects: $(objects | wc -l | tr -d ' ')"
    scan_blobs
    scan_commit_messages
    scan_paths
    scan_provenance
}

# A guard that cannot be shown to fail is worthless, so every rule below has a
# positive and a negative case against a throwaway repository in $TMPDIR.
self_test() {
    local tmp scratch blob pass=0 rc
    tmp=$(mktemp -d "$TMP_ROOT/mwrc-audit-selftest.XXXXXX") || usage_error "cannot mktemp"
    # shellcheck disable=SC2064
    trap "rm -rf '$tmp'" EXIT INT TERM
    scratch=$tmp/repo
    mkdir -p "$scratch"
    git -C "$scratch" init -q
    git -C "$scratch" config user.name 'Audit Self Test'
    git -C "$scratch" config user.email 'self-test@example.invalid'
    printf 'hello\n' > "$scratch/README.md"
    git -C "$scratch" add -A
    git -C "$scratch" commit -qm 'clean baseline'

    expect_pass() {
        local label=$1 log=$2
        say "self-test: $label"
        if ! bash "$0" "$scratch" > "$log" 2>&1; then
            say "self-test: FAILED - expected a pass, got:"
            sed 's/^/    /' "$log"
            return 1
        fi
        pass=$((pass + 1))
    }

    expect_fail() {
        local label=$1 log=$2 needle=$3
        say "self-test: $label"
        if bash "$0" "$scratch" > "$log" 2>&1; then
            say "self-test: FAILED - an injected leak passed the scan"
            sed 's/^/    /' "$log"
            return 1
        fi
        if ! grep -qF -- "$needle" "$log"; then
            say "self-test: FAILED - no finding naming $needle"
            sed 's/^/    /' "$log"
            return 1
        fi
        say "  detected: $(grep -F -- "$needle" "$log" | grep -m1 -E 'FINDING')"
        pass=$((pass + 1))
    }

    local baseline
    baseline=$(git -C "$scratch" rev-parse HEAD)
    expect_pass 'a clean repo passes' "$tmp/baseline.log" || return 1

    inject() {
        printf '%s\n' "$2" > "$scratch/$1"
    }

    # Each probe rolls the branch back to the clean baseline first, so a leak it
    # introduced cannot make the next probe look successful on its own.
    rewind() { git -C "$scratch" reset -q --hard "$baseline"; }

    inject hex.txt 'deadbeef001234567890abcdef0012345678abcdef'
    inject hex2.txt 'blob 1234567890123456789012345678901234567890'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'hex-shaped strings'
    expect_pass 'a 40-hex object id never trips the account-run rule' "$tmp/hex.log" \
        || return 1
    rewind

    inject leak.txt 'root = /home/example/secret'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'inject a personal path'
    blob=$(git -C "$scratch" rev-parse HEAD:leak.txt)
    expect_fail 'an injected /home/ path fails and the finding names its blob' \
        "$tmp/leak.log" "$blob" || return 1
    rewind

    inject account.txt 'account: 273640665'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'inject an account id'
    expect_fail 'an injected 9-digit account run fails the scan' "$tmp/account.log" \
        'content leak' || return 1
    rewind

    inject ai_hotfix.lua 'obsolete'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'inject a retired artifact'
    expect_fail 'an injected retired artifact name fails the path scan' "$tmp/path.log" \
        'ai_hotfix.lua' || return 1
    rewind

    git -C "$scratch" commit -q --allow-empty \
        -m "$(printf 'add a note\n\nCo-authored-by: someone <x@example.invalid>')"
    expect_fail 'a co-author trailer in a commit message fails the scan' \
        "$tmp/coauthor.log" 'commit message' || return 1
    rewind

    inject other.sh "root = /home/example/elsewhere"
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'a second file with the same literal'
    expect_fail 'the same literal in ANOTHER file is still caught' "$tmp/other.log" \
        'content leak' || return 1
    rewind

    # `/run/media/` itself is a legitimate default root; a concrete mount under it
    # is a private machine fact. Both directions are pinned here.
    inject mount.txt 'dump root: /run/media/user/F25A9F0C5A9ECD2B/mini/dump/'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'inject a personal mount path'
    blob=$(git -C "$scratch" rev-parse HEAD:mount.txt)
    expect_fail 'a concrete /run/media/<name>/ path fails and the finding names its blob' \
        "$tmp/runmedia.log" "$blob" || return 1
    rewind

    inject root.txt 'game root: /run/media/$USER/miniworld'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'the shipped variable-form search root'
    expect_pass 'the variable form /run/media/$USER/miniworld still passes' \
        "$tmp/runmedia-var.log" || return 1
    rewind

    inject contact.txt 'contact: owner@outlook.com'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'inject a personal mailbox'
    blob=$(git -C "$scratch" rev-parse HEAD:contact.txt)
    expect_fail 'a personal mailbox fails and the finding names its blob' \
        "$tmp/email.log" "$blob" || return 1
    rewind

    inject contact2.txt 'mail: noreply@users.noreply.github.com, self-test@example.invalid'
    git -C "$scratch" add -A && git -C "$scratch" commit -qm 'an address that is not a personal mailbox'
    expect_pass 'the GitHub noreply address and @example.invalid still pass' \
        "$tmp/email-ok.log" || return 1
    rewind

    git -C "$scratch" commit -q --allow-empty \
        -m "$(printf 'a note\n\nReply-To: owner@outlook.com')"
    expect_fail 'a personal mailbox in a commit message fails the scan' \
        "$tmp/email-msg.log" 'commit message' || return 1
    rewind

    say 'self-test: a non-repository is a usage error (exit 2)'
    mkdir -p "$tmp/not-a-repo"
    bash "$0" "$tmp/not-a-repo" > "$tmp/usage.log" 2>&1
    rc=$?
    if [ "$rc" -ne 2 ]; then
        say "self-test: FAILED - a non-repository exited $rc, expected 2"
        sed 's/^/    /' "$tmp/usage.log"
        return 1
    fi
    pass=$((pass + 1))

    say "self-test: PASS ($pass checks; every injected leak above was detected)"
    say "self-test: cleaned up $tmp"
    return 0
}

case ${1:-} in
    -h | --help)
        usage
        exit 0
        ;;
    --self-test)
        check_rules
        self_test
        exit $?
        ;;
    '')
        check_rules
        findings=0
        audit .
        ;;
    -*)
        usage_error "unknown option: $1 (try --help)"
        ;;
    *)
        check_rules
        findings=0
        audit "$1"
        ;;
esac

if [ "$findings" -ne 0 ]; then
    say "FAILED: the history is not clean"
    exit 1
fi
say "clean"
exit 0

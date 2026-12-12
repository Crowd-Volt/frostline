#!/usr/bin/env bash
# The lab tree's prebuilt frostline-core, which lab_down.sh runs to stop the tree's launch.   lab_core.sh build|check|source TREE
#
# Labs have no Go toolchain, so a lab tree never builds its core: the core is built where Go is (the canary's inputs, an overlay's
# staging) and shipped with the tree in TREE/lab-core/, beside a stamp that ties it to the tree:
#   source <sha256 of every file under TREE/go, by path>   the Go sources it was built from (a dangling link under a testdata folder,
#                                                          as the autopsy cases hold, counts by its target text; any link that
#                                                          resolves, a link outside testdata, a FIFO, socket or device is refused:
#                                                          an import or embed would follow what the digest cannot see)
#   binary <sha256 of TREE/lab-core/frostline-core>         the binary itself
#   build TREE   build TREE/go's frostline-core (go/cmd/frostline-core/build.sh) into TREE/lab-core and write the stamp; needs Go
#   check TREE   exit 0 when the stamp names TREE/go as it is now and the binary beside it; else one line naming what differs
#   source TREE  print the source digest of TREE/go
# A tree whose go/ changed after the build fails the check: the binary is not that tree's, and lab_down.sh refuses to run it.
set -uo pipefail

# source_digest TREE: sets `digest` to the digest of TREE/go (every regular file's "sha256  ./path" line, sorted by path, then each
# testdata link's "link ./path -> target" line, hashed again), or sets `digest_why` and returns 1. Runs in this shell, not a
# subshell, so the reason reaches the caller.
source_digest() {
    local go=$1/go odd sums links
    digest="" digest_why=""
    if [ ! -d "$go" ] || [ -L "$go" ]; then digest_why="the tree has no go folder (or it is a link)"; return 1; fi
    odd=$(cd "$go" && find . ! -type d ! -type f ! -type l -print | head -n 1)
    [ -z "$odd" ] || { digest_why="go/ holds something that is not a file, folder or link: $odd"; return 1; }
    odd=$(cd "$go" && find . -type l ! -path '*/testdata/*' -print | head -n 1)
    [ -z "$odd" ] || { digest_why="go/ holds a link outside a testdata folder, which the build would follow: $odd"; return 1; }
    # a testdata path can still be imported or embedded: only a dangling link there is kept, and nothing behind a link is walked
    odd=$(cd "$go" && find . -type l -path '*/testdata/*' ! -xtype l -print | head -n 1)
    [ -z "$odd" ] || { digest_why="go/ holds a testdata link that resolves, which an import or embed would follow: $odd"; return 1; }
    sums=$(cd "$go" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum) ||
        { digest_why="a file under go/ cannot be read"; return 1; }
    links=$(cd "$go" && find . -type l -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' l; do printf 'link %s -> %s\n' "$l" "$(readlink -- "$l")"; done) ||
        { digest_why="a link under go/ cannot be read"; return 1; }
    digest=$(printf '%s\n%s\n' "$sums" "$links" | sha256sum | cut -c1-64)
}

# stamp_field STAMP NAME: the 64-hex value of the stamp's NAME line, or nothing
stamp_field() {
    sed -n "s/^$2 \([0-9a-f]\{64\}\)\$/\1/p" "$1" 2>/dev/null | head -n 1
}

# check_core TREE BINARY: BINARY is the one TREE/lab-core's stamp names, and the stamp names TREE/go as it is now
check_core() {
    local stamp=$1/lab-core/frostline-core.stamp want_source want_binary have
    [ ! -L "$1/lab-core" ] || { echo "lab-core is a link"; return 1; }
    [ -f "$stamp" ] && [ ! -L "$stamp" ] || { echo "no stamp (lab-core/frostline-core.stamp)"; return 1; }
    want_source=$(stamp_field "$stamp" source)
    want_binary=$(stamp_field "$stamp" binary)
    [ -n "$want_source" ] && [ -n "$want_binary" ] || { echo "the stamp has no source or binary line"; return 1; }
    have=$(sha256sum < "$2" | cut -c1-64)
    [ "$have" = "$want_binary" ] || { echo "the binary is not the one the stamp names (${have:0:12}, stamp ${want_binary:0:12})"; return 1; }
    source_digest "$1" || { echo "$digest_why"; return 1; }
    [ "$digest" = "$want_source" ] || { echo "the tree's go sources changed since the build (${digest:0:12}, stamp ${want_source:0:12})"; return 1; }
}

# only run as a command; lab_down.sh sources this file for check_core
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    [ $# = 2 ] || { echo "usage: $0 build|check|source TREE" >&2; exit 2; }
    tree=$(cd "$2" && pwd) || exit 2
    case $1 in
    source) if source_digest "$tree"; then echo "$digest"; else echo "lab_core: $tree: $digest_why" >&2; exit 1; fi ;;
    check)
        why=$(check_core "$tree" "$tree/lab-core/frostline-core" 2>&1) || { echo "lab_core: $tree: $why" >&2; exit 1; }
        echo "lab_core: $tree/lab-core/frostline-core is the tree's ($(stamp_field "$tree/lab-core/frostline-core.stamp" source | cut -c1-12))"
        ;;
    build)
        source_digest "$tree" || { echo "lab_core: $tree: $digest_why" >&2; exit 1; }
        before=$digest
        [ ! -L "$tree/lab-core" ] || { echo "lab_core: $tree/lab-core is a link" >&2; exit 1; }
        mkdir -p "$tree/lab-core" || exit 1
        new=$(mktemp -d "$tree/lab-core/.build.XXXXXX") || exit 1
        trap 'rm -rf -- "$new"' EXIT
        GOWORK=off bash "$tree/go/cmd/frostline-core/build.sh" "$new/frostline-core" < /dev/null || { echo "lab_core: the build failed" >&2; exit 1; }
        source_digest "$tree" && [ "$before" = "$digest" ] || { echo "lab_core: $tree/go changed during the build" >&2; exit 1; }
        after=$digest
        printf 'source %s\nbinary %s\n' "$after" "$(sha256sum < "$new/frostline-core" | cut -c1-64)" > "$new/frostline-core.stamp"
        chmod 755 "$new/frostline-core" && chmod 644 "$new/frostline-core.stamp" &&
            mv -f -- "$new/frostline-core" "$tree/lab-core/frostline-core" &&
            mv -f -- "$new/frostline-core.stamp" "$tree/lab-core/frostline-core.stamp" || exit 1
        echo "lab_core: built $tree/lab-core/frostline-core (source ${after:0:12})"
        ;;
    *) echo "usage: $0 build|check|source TREE" >&2; exit 2 ;;
    esac
fi

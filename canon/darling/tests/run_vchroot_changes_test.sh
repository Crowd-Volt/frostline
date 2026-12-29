#!/usr/bin/env bash
# D449: a path is answered as the walk answers it also right after another process has changed a folder on its way: renamed it, removed it, put a
# link, a file or another folder in its place, exchanged two, made the same name in another case, mounted something over it or taken it away.
# vchroot_changes.c compiles the tree's own vchroot_userspace.c and asks every path both ways after each of 20,000 changes.
# D457: so are the paths that leave through /Volumes/SystemRoot.
# D452: so are the names of a large folder that is kept, after each of 4,000 changes of its names and of the folder.
set -euo pipefail
darling=$(realpath "${1:?usage: run_vchroot_changes_test.sh DARLING_TREE}")
self=$(realpath "$0")
if [ -z "${FL_VCHROOT_WORK:-}" ]; then   # as in run_vchroot_fast_dirs_test.sh: the mounts are in the second process's namespace, and gone before the clean-up
    work=$(realpath "$(mktemp -d)")
    trap 'rm -rf --one-file-system -- "$work"' EXIT
    ns=(env FL_VCHROOT_MOUNTS=)
    if unshare -rm true 2>/dev/null; then ns=(env FL_VCHROOT_MOUNTS=mounts unshare -rm); fi
    rc=0; FL_VCHROOT_WORK=$work "${ns[@]}" bash "$self" "$darling" || rc=$?
    exit "$rc"
fi
tmp=$FL_VCHROOT_WORK emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
ulimit -c 0
mkdir -p "$tmp/darling" "$tmp/one/root" "$tmp/two/root" "$tmp/three/root" "$tmp/four/root"
ln -s "$emu/include" "$tmp/darling/emulation"
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -Wno-unused-function -fsanitize=address,undefined -fno-sanitize-recover=all -I "$tmp" -I "$emu/src/linux_premigration" \
    -o "$tmp/changes" "$(dirname "$self")/vchroot_changes.c"
timeout 300 "$tmp/changes" "$tmp/one/root" 20000
timeout 300 "$tmp/changes" "$tmp/four/root" 20000 outside
timeout 300 "$tmp/changes" "$tmp/three/root" 4000 large
if [ -n "$FL_VCHROOT_MOUNTS" ]; then timeout 300 "$tmp/changes" "$tmp/two/root" 20000 mounts; else echo "SKIP mounts: no user namespace here"; fi

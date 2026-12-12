#!/usr/bin/env bash
# The lab route's own stop: ends the session a lab tree's `up` started.   lab_down.sh [--session SID] [--timeout S]
#
# A lab-tree launch runs as the developer, with its state in the tree's own folders, which the account's installed core does not
# serve: its `down` writes the stop request in the installed state folder, and the lab supervisor never sees it (canary 11-29:
# `down` timed out after 240 s). So the tree stops its own launch with its own core: the tree's prebuilt frostline-core
# (TREE/lab-core, built where Go is and shipped with the tree: lab_core.sh; labs have no Go and nothing here builds) runs its
# one-shot `stop` (go/cli/labstop) on the tree's state and runs, as the developer. The core runs only when its stamp names it
# and the tree's go/ as it is now; a missing or mismatched core is refused in one object that names the fix, with no other core
# tried. The session record is the account core's, read and written
# through its socket. The stop has no kit custody (no mount helper, refill or order kick, which a lab tree's launch never had)
# and leaves any background build alone. lab_down.py wrote a doctor report for a `--doctor` launch; that is dropped, and no lab
# route caller passes `--doctor`. It prints one JSON object and exits 0 when the session is stopped or there
# was nothing of the tree to stop: the lab scripts call it after every launch, however it ended. Every frostline-core has the
# `stop` entry; it acts only as its caller, over the caller's own core socket. Only a lab tree's scripts call it.
# The core is copied to a private folder of this user's (XDG_RUNTIME_DIR, else ~/.cache) and the copy is checked and run: never
# the state's tmp, which a launch grants its guest (verdict_store.guest_roots), so the device still running could swap or plant
# what this script runs, and nothing can swap the binary between the check and the run.
set -uo pipefail
tree=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)   # the path the callers name, as the lab's runs are recorded (LAB_HOME/stack/runs)
state=${FROSTLINE_STATE:-/run/ios-linux-lab-1000}
work=""
fail() {
    [ -z "$work" ] || rm -rf -- "$work"
    printf '{"ok":false,"error":"internal","cmd":"lab-down","message":"%s"}\n' "$1"
    exit 1
}
trap 'fail "the stop was interrupted"' INT TERM
base=${XDG_RUNTIME_DIR:-}
if [ -z "$base" ] && [ -n "${HOME:-}" ]; then base=$HOME/.cache; mkdir -p -m 700 "$base" 2>/dev/null; fi
[[ -n $base && -d $base && ! -L $base && -O $base ]] || fail "no private folder of this user's for the core (XDG_RUNTIME_DIR or ~/.cache)"
for old in "$base"/frostline-lab-down.*; do   # a killed call's copy (a SIGKILL runs no trap): its pid is gone
    pid=${old#"$base"/frostline-lab-down.}
    pid=${pid%%.*}
    [[ -d $old && ! -L $old && -O $old && $pid =~ ^[0-9]+$ ]] && ! kill -0 "$pid" 2>/dev/null && rm -rf -- "$old"
done
work=$(mktemp -d "$base/frostline-lab-down.$$.XXXXXX") || { work=""; fail "cannot make the private folder"; }
core=$work/frostline-core   # this call's own copy: a concurrent call never runs another's binary
fix="build it where Go is: bash stack/tools/lab_core.sh build TREE, and ship TREE/lab-core with the tree"
shipped=$tree/lab-core/frostline-core
[[ ! -L $tree/lab-core && -f $shipped && ! -L $shipped ]] || fail "the lab tree has no prebuilt frostline-core (lab-core/frostline-core): $fix"
cp -- "$shipped" "$core" && chmod 700 "$core" || fail "cannot copy the lab tree's frostline-core to the private folder"
# shellcheck source=lab_core.sh
. "$tree/stack/tools/lab_core.sh" || fail "the lab tree has no stack/tools/lab_core.sh"
why=$(check_core "$tree" "$core") || fail "the lab tree's frostline-core is not this tree's: $why; $fix"
trap : INT TERM   # a signal to this script alone lets the running stop answer; a stop killed before it answered is said below
"$core" stop --state "$state" --runs "$tree/stack/runs" "$@"
rc=$?
[ "$rc" -le 128 ] || fail "the stop was interrupted"
[ "$rc" != 126 ] && [ "$rc" != 127 ] || fail "the lab tree's frostline-core did not run"
rm -rf -- "$work"
exit "$rc"

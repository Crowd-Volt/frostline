# Linux ARM bootstrap: core host build and static gate

This component builds the Darling ARM64 fork's core host pieces on the Linux
ARM box and checks the acquired iOS 26.5 arm64 runtime statically. It never
executes an iOS or Darwin binary. A successful core build means the code
compiled and linked; it says nothing about running Apple code.

Private state lives in `/home/user/work/ios-linux-lab/arm-bootstrap/` on the
ARM box (`src/`, `toolchain/`, `deps/`, `build/`, `runs/`). The pinned Darling
cache in `arm64-bootstrap/src/darling-arm64` is only read, through
`git clone --no-local`.

## Core build

`inputs.lock.json` pins the fork (b91f0948, tree 149df6c3, 135 fetched
submodules) and a private Swift 6.3.3 toolchain (Clang 21). It also lists
Boost packages for `src/buildtools/Rez`, but the measured baseline configured
without them: `COMPONENTS=core` does not configure Rez, so `deps` and
`--with-deps` are not part of the core build.

The unmodified baseline is built first. Fixes live in `patches/`, are pinned
by hash in `inputs.lock.json`, and are applied only to a fresh source label
created with `source --patched`; each states the failing build record it
answers and the source it was checked against.

```sh
python3 core_build.py source --label L
python3 core_build.py toolchain
python3 core_build.py deps
python3 core_build.py configure --label L [--with-deps]
python3 core_build.py build --label L
python3 core_build.py inspect --label L
```

Configure uses `COMPONENTS=core`, arm64 only, no Metal, no Python 2 bytecode
and no ccache. Builds run under `taskset -c 2,3`, `ninja -j2` and a 12 GiB
address-space limit. Each step writes `runs/<label>/<step>.json` with the
exact commands, exit status, durations, log hashes and first errors.

## Load closure

`closure.py` computes the dyld_sim + libSystem load closure inside a runtime
root by reading Mach-O load commands only. It resolves every path component
itself, follows relative symlinks only inside the root, reports absolute
symlinks and escapes instead of following them, and accepts a missing
dependency only when it is declared with `--host-provided`. It writes two
tiers: the libSystem layer (no upward edges; not launchable alone) and the
full launch closure (every edge kind, as dyld_sim loads it).

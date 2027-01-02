# Install

Frostline runs arm64 iOS **simulator** builds on arm64 Linux, so you or an agent can launch apps, tap, type, swipe,
read the accessibility tree and record video, with the `frostline` command or over MCP. If somebody already runs a box
for you, skip this page: use it over `ssh`, or with [the laptop client](laptop.md). Read
[SECURITY.md](../SECURITY.md) before installing: the installer runs as root (Frostline itself does not).

> Frostline is an independent project. It is not affiliated with, endorsed by, or sponsored by Apple Inc. No part of iOS, the simulator runtime or Xcode is in this repository or its releases; some Apple open-source components are, under their own licences ([THIRD-PARTY-NOTICES](../THIRD-PARTY-NOTICES)). You obtain Apple's software yourself, lawfully, under Apple's terms: the iOS simulator runtime (the installer downloads it from Apple on your machine) and Xcode (to build apps). Apple, iOS, iPhone, Mac, and Xcode are trademarks of Apple Inc. See [NOTICE](../NOTICE).

## Contents

- [Install on the box (everyone)](#install-on-the-box-everyone): one line
- [Connect a laptop (optional)](#connect-a-laptop-optional)
- [Where does iOS come from?](#where-does-ios-come-from)
- [1. Machine requirements](#1-machine-requirements)
- [2. Download and verify by hand](#2-download-release-assets)
- [3. Install options](#3-install): your own runtime copy, XCTest, teams, timings
- [iOS 27.2 beside iOS 26.5 (early)](#ios-272-beside-ios-265-early): set it up, use it, take it off again
- [4. First run](#4-first-run)
- [5. Driving apps and connecting agents](#5-driving-apps-and-connecting-agents)
- [6. Updating and troubleshooting](#6-updating--troubleshooting)
- [7. Uninstall](#7-uninstall)

## Install on the box (everyone)

The box is the machine where Frostline is installed and your devices run. On an arm64 Ubuntu 24.04 machine, as the account that will use Frostline (not root):

```sh
curl -fsSL https://frostline.sh | bash
```

What it does, step by step, with progress for each part (MEASURED 2026-12-16 on a fresh 8-vCPU Azure VM,
`Standard_D8ps_v6` with a 128 GB Premium SSD, kit 4.38.42 with the packages started beside the first launch):

| Step | Size | Time |
|---|---|---|
| Download the newest release's installer and kit (and the sample app) into `~/frostline`; check `SHA256SUMS` against the release key it carries and the files against `SHA256SUMS` | about 250 MB | 2 s |
| Check the machine, refresh the package lists, unpack the kit to `/opt/frostline` | | 13 s |
| Download Apple's iOS 26.5 simulator runtime from Apple (anonymous, no Apple ID) and check every file against a pinned manifest | 8.5 GB | 3 min 54 s (36 MB/s) |
| Seal the runtime, prepare launch inputs, check the sealed copy | | 47 s |
| Check and fingerprint the runtime, then launch Settings once (the machine's one-time work) | | 1 min 45 s |
| Ubuntu packages: Mesa and LLVM 19 (apps that draw with Metal), ffmpeg and build-essential, installed beside that first launch | about 1 GB | 0 s more (44 s and 42 s, inside the first launch) |
| Self-test (`frostline doctor`) and publish the account's views | | 3 s |
| **Total** | | **6 min 45 s** |

Apple's download speed moves the total most: the same steps with a 55 MB/s download (2 min 36 s) come to about
5 min 40 s. The shared cache keeps building after the installer returns: `frostline wait --for cache-ready` returned
85 s later, and the next `frostline up settings` took 9.2 s; a launch before that works, uncached (14.9 s).

The download from Apple and the disk set most of the time: a Standard SSD made the same install take 11 to 12 minutes
on a 4-vCPU VM. It needs 45 GB free; what the install uses is in [numbers](numbers.md#install).

- `https://frostline.sh` serves `get.sh` from the top of this repository. To read it before it runs:
  `curl -fsSL https://frostline.sh -o get.sh`, then `bash get.sh`.
- Options for the installer go after `bash -s --`: `... | bash -s -- --team` sets up a [team box](team.md).
- `FROSTLINE_VERSION=TAG` installs a given release, `FROSTLINE_RELEASE_URL=URL` installs from a mirror folder that
  holds a release's files (`https://` or `file://`), and `FROSTLINE_DIR=DIR` keeps the files in a folder of your own
  other than `~/frostline` (one that other accounts can write to is refused). Put them before `bash`:
  `curl ... | FROSTLINE_VERSION=TAG bash`.
- Every release is checked against the release key in `get.sh` itself, whichever mirror it comes from. A release older
  than the installed one is refused unless you pass `--allow-downgrade` (`... | bash -s -- --allow-downgrade`).
- A second run reuses the downloaded files and installs again; it is also how you update.
- Then: `frostline doctor` checks the box and prints a fix for each problem it finds.

## Connect a laptop (optional)

If you or your agent work on the box, or over `ssh`, you are done. To use builds, Metro or backends that are on your laptop, add
[the laptop client](laptop.md): that page says when it is worth it, and how to install it.

## Where does iOS come from?

From Apple, to your machine. Frostline does not include iOS: no part of iOS, the simulator runtime or Xcode is in this
repository or its releases.

- **What is downloaded.** Apple's iOS 26.5 simulator runtime (build 23F77, 8.5 GB): the system frameworks your app runs against.
- **From where.** The installer asks Apple's update service (`gdmf.apple.com`) and downloads from Apple's servers
  (`updates.cdn-apple.com`), straight to your machine. It needs no Apple ID and uploads
  nothing.
- **What the maps need.** Setup then gets about 50 MB more from Apple, once: the styles and icons that MapKit fetches before it draws a
  map. Apple's own map service asks for them, on a phone without an app. `--no-prewarm` or `FROSTLINE_MAP_STORE=0` leaves this out;
  then each app fetches them itself when it first shows a map.
- **How it is checked.** Every file must match a manifest that is fixed in the Frostline release. A runtime that differs is
  refused.
- **Your own copy instead.** `--import-from PATH` takes a copy you got from Apple, for example with Xcode:
  [bring your own runtime](#bring-your-own-runtime).
- **What Frostline does ship of Apple's.** Some open-source components, under their own licences
  ([THIRD-PARTY-NOTICES](../THIRD-PARTY-NOTICES)), and facts about the runtime, such as file names and hashes
  ([the full list](#bring-your-own-runtime)).
- **Apple's terms.** Frostline is not affiliated with Apple. Apple's software comes to you under Apple's terms, not ours. Read
  them yourself: these pages do not tell you what they allow. See [NOTICE](../NOTICE).

## 1. Machine Requirements

| Requirement | Minimum / Supported | Notes |
|---|---|---|
| **Architecture & CPU** | **ARM64 (`aarch64`), ARMv8.4+** with `ilrcpc` and `jscvt` | `uname -m` must print `aarch64`, and `grep -m1 Features /proc/cpuinfo` must include `ilrcpc`, `jscvt`, `atomics`, `asimdrdm`, `lrcpc`, and `sha2` (DisplayHost hashes scene images with the SHA-256 instructions). Tested CPUs: **Neoverse N2** (Azure Cobalt 100 / `Standard_D*ps_v6`), **Neoverse V1** (AWS Graviton3 `m7g`, MEASURED 2026-12-18, kit 4.38.47) and **Neoverse V2** (AWS Graviton4 `c8g`). Expected to work, not tested: other Neoverse V2 machines (Graviton4 `m8g`/`r8g`, Google Cloud Axion, NVIDIA Grace) and newer cores (Neoverse N3/V3). **Older ARM cores fail with `SIGILL` (illegal instruction):** AWS Graviton2 (`m6g`/`c6g`/`t4g`/`g5g`), Ampere Altra (Neoverse N1), and Raspberry Pi / Cortex-A7x boards. Both `install.sh` and `frostline doctor` detect missing features and refuse to install. |
| **OS** | **Ubuntu 24.04 LTS arm64** | The supported distribution. Ubuntu 26.04 LTS is tested too, without Metal for now ([matrix](#tested-on-matrix)). Other Linux distributions are untested. |
| **Kernel** | **Linux 6.12+**: Landlock ABI 6, the `PROCMAP_QUERY` ioctl and `CONFIG_ANON_VMA_NAME`; 6.13+ for headless XCTest | `install.sh` and `frostline doctor` refuse a kernel whose version is below 6.12, then ask the running kernel for each feature below; a Landlock probe that cannot answer is a refusal, and a `PROCMAP_QUERY` probe that cannot answer is a warning (every 6.12 kernel has it). Every device runs in a Landlock domain that stops it from signalling, or connecting to the abstract unix sockets of, processes outside it, which needs Landlock ABI 6 (Linux 6.12); on an older kernel every launch refuses (MEASURED 2026-12-18 on 6.8, kit 4.38.47). mldr needs `PROCMAP_QUERY` (6.11). mldr also names its guard reservations (`prctl(PR_SET_VMA_ANON_NAME)`), which needs a kernel built with `CONFIG_ANON_VMA_NAME`. No version implies it, so the installer and doctor name one page and refuse unless the kernel keeps the name. Without it, every app aborts at start (MEASURED 2026-12-19 on Debian 13, kit 4.38.47). The Ubuntu 24.04 and 26.04 `linux-aws` and `linux-azure` kernels have it. `PIDFD_GET_INFO` (6.13) is needed only for headless XCTest and `device spawn`, so its absence is a warning. Ubuntu 24.04's 6.8 GA and `-lts-24.04` kernels are refused before any change: install Ubuntu 24.04 HWE (`sudo apt-get install -y linux-generic-hwe-24.04 && sudo reboot`) or your cloud's rolling kernel (`linux-azure`, `linux-aws`, `linux-gcp`, `linux-oracle`). Ubuntu 22.04 has no kernel new enough (its HWE and cloud kernels are 6.8). Debian 13's kernels pass the version floor, but none has `CONFIG_ANON_VMA_NAME` (6.12 and `trixie-backports` 7.3, cloud and generic), so Debian 13 is refused (see the last row of the matrix). The installer prints the fix for the distribution it finds. |
| **Page size** | **4 KiB** | `getconf PAGESIZE` must print `4096`. 16 KiB / 64 KiB kernels (Asahi Linux, stock Raspberry Pi 5 kernel) cannot run Darling arm64. |
| **CPUs** | **2 vCPUs minimum**; **8 recommended** | Installer warns on 2–3 vCPUs (launches are faster with 4 or more). 4 and 8 vCPUs are tested. A box starts a new device while its CPU and memory have room for it, up to a count that follows its memory ([capacity](../canon/docs/ALPHA-KNOWN-ISSUES.md#devices-and-sessions)); an administrator can cap it at N devices with `FROSTLINE_MAX_DEVICES=N` on the core's unit. How many busy devices ran on which box: [numbers](numbers.md#density-on-frostline-010); measure your own with [the bench](../canon/ci/examples/bench/). |
| **Memory (RAM)** | **8 GiB machine minimum** (`MemTotal >= 7400 MiB`); **16 GiB recommended** | Installer refuses below `7400 MiB` and warns below `11400 MiB` (12 GiB). A box keeps 2 GiB plus 20 % of its memory free, and starts a device only while that device's expected memory fits in the rest. Stop devices before an update on an 8 GiB box: there a shared-cache rebuild beside 3 devices was killed by the kernel. Devices and memory measured on 8, 16 and 32 GiB boxes: [numbers](numbers.md#density-on-older-kits); a large app needs more. |
| **Disk** | **45 GB free minimum** for a first install; **80 GB+ comfortable** | Installer refuses below 45 GB free for a first install (`FLOOR_DISK_GB=45`, `SETUP_KEEP_FREE_GB=15`; 36 GB with `--no-prewarm`, the GitHub Action's mode, `FLOOR_DISK_NO_PREWARM_GB`: setup's streamed route only, and the disk-image fallback refuses before its download when it does not fit), An update asks for what it needs until its first device is up: the 10 GB every launch asks to find free, the kit and a shared cache, about 15 GB in all. Disk the install uses: [numbers](numbers.md#install). Fast SSD write throughput matters more than CPU count for install time. |
| **Access & init** | `sudo`, **`systemd` as PID 1**, Python 3.12+ | Launches run as `systemd --user` units. Tested in privileged Docker; an unprivileged Incus or LXD container [serves one account](#one-file-system). Not in WSL. |
| **Network** | Outbound HTTPS | Needed for Ubuntu `apt` packages and Apple's iOS 26.5 simulator runtime (~8.5 GB, downloaded anonymously from `gdmf.apple.com` and `updates.cdn-apple.com`; no Apple ID), unless you bring the runtime yourself (`--import-from`, §3). |
| **GPU** | None required | All rendering runs in software. |

### Tested-On Matrix

| Environment | Status | Notes |
|---|---|---|
| Azure Arm VMs (`Standard_D4ps_v6`, `Standard_D8ps_v6`, Cobalt 100 / Neoverse N2), Ubuntu 24.04 arm64, 6.12+ kernel | **Tested (MEASURED, latest 2026-12-16, kit 4.38.43)** | All fresh-VM install timings ([numbers](numbers.md#install)), floor tests (including 8 GiB / 41 GB free), and multi-app board runs were measured here. |
| AWS Graviton4 (`c8g.2xlarge`, Neoverse V2), Ubuntu 24.04 arm64, `7.0.0-aws` kernel, 4 KiB pages | **Tested (MEASURED 12-13)** | alpha-4.38.37: installer 369 s on a 60 GB gp3 disk, `frostline doctor` clean, 8 devices ready at once in 15.1 s (about 524 MiB each), 48 of 48 flow steps passed, no `SIGILL`. Other Graviton4 shapes (`m8g`/`r8g`) have the same cores. |
| AWS Graviton3 (`m7g.large`, Neoverse V1), Ubuntu 24.04 arm64, `7.0.0-aws` kernel | **Tested (MEASURED 2026-12-18, kit 4.38.47)** | 2 vCPU, 8 GiB, 60 GB gp3: the one-line install took 497 s (first launch 3 min 9 s, uncached), Settings came up in 52 s uncached, and a 21-step ParityLab flow passed 21 of 21. No `SIGILL`. `c7g`/`r7g` have the same cores. |
| AWS Graviton4 (`m8g.xlarge`, Neoverse V2), Ubuntu 26.04.1 arm64, `7.0.0-1021-aws` kernel, Python 3.14 | **Tested (MEASURED 2026-12-18, kit 4.38.47 with the namespace-holder fix of release 0.2.0)** | 4 vCPU, 16 GiB, 60 GB gp3: the one-line install took 342 s with no workaround (the installer warns that the OS is not 24.04), Settings first launch 1 min 35 s, tap and `down` worked; doctor's kernel, PROCMAP_QUERY, PIDFD_GET_INFO and launch-namespace rows ok. Kit 4.38.47 as released cannot start a device here (26.04's coreutils `sleep` refuses the namespace holder's start). Apps that draw with Metal are refused on 26.04 for now: the kit's Vulkan driver needs LLVM 20, which 26.04 does not ship. |
| Google Cloud Axion, NVIDIA Grace | **Untested (spec-compatible)** | Carry `ilrcpc` + `jscvt` by hardware spec; use Ubuntu 24.04 arm64 with a 6.12+ kernel. |
| Ubuntu 24.04 arm64 VM on Apple Silicon (OrbStack, UTM, Parallels) | **Untested (expected compatible)** | Must use 4 KiB kernel pages and a 6.12+ kernel (a stock Ubuntu 24.04 cloud image boots 6.8: install the HWE kernel first). |
| GitHub-hosted `ubuntu-24.04-arm` (private repository: 2 vCPU, 8 GiB) | **Tested (MEASURED 2026-12-02, alpha-4.38.10; 2026-12-16, kit 4.38.41: [CI](ci.md#how-long-it-takes-and-caching))** | Ships with about 34 GB free (a public repository's 4-vCPU runner about 106 GB, MEASURED 2026-12-18, Frostline 0.1.0); the action's install asks 36 GB (`--no-prewarm`), deletes unused SDKs only until it has that, and runs `sudo chmod go-w /opt`. |
| Privileged Docker container on an Ubuntu 24.04 arm64 host | **Tested (MEASURED 2026-12-02, on a kit before 4.38.11)** | [Container example](../canon/ci/examples/ios-on-linux/container/); a privileged container is root on its host. |
| x86_64 / Intel / AMD; AWS Graviton2 (`m6g`/`c6g`/`t4g`/`g5g`); Ampere Altra (Neoverse N1); Raspberry Pi / Cortex-A7x; 16K/64K page kernels; kernels older than 6.12 (no Landlock ABI 6); Ubuntu 22.04 and older (no 6.12 kernel, Python 3.10); Amazon Linux 2023 (glibc 2.34, Python 3.9, no apt); Debian 13 (no Debian kernel has `CONFIG_ANON_VMA_NAME`, MEASURED 2026-12-19, kit 4.38.47: every app aborted at start; a kernel built with it is untested, and the trixie cloud image also lacks `dbus-user-session`, which the `systemd --user` units need: `sudo apt-get install -y dbus-user-session`, then log in again); rootless Podman (its account cannot make the shared store's idmapped mounts); WSL | **Unsupported** | Graviton2 (`g5g`) was measured failing at launch with `SIGILL`; installer now blocks unsupported CPUs and kernels up front. |

## 2. Download Release Assets

The quick install does this for you. To do it by hand:

Download `install-RELEASE.sh`, `frostline-kit-RELEASE.tar`, `SHA256SUMS` and `SHA256SUMS.sig` from the
[release page](https://github.com/crowd-volt/frostline/releases) into a directory, and the release key
`canon/ci/release-key.pub` from this repository
(not from the release page). Verify before running anything:

```sh
mkdir -p ~/frostline && cd ~/frostline
# Download the release assets and release-key.pub into this folder, then verify:
openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS
grep -E '  (install-.*\.sh|frostline-kit-.*\.tar)$' SHA256SUMS | sha256sum -c -
```

The first line must print `Verified OK`, the second `OK` for both files; a file that is missing fails it.
Keep only the one installer and the one kit in the folder. The signature vouches for `SHA256SUMS`, `SHA256SUMS` for the
installer, and the installer installs only the kit archive it was released with: it refuses any other kit archive, also one
passed with `--kit` and also with `--force`. (`--kit` naming an already unpacked kit directory, as `frostline update --rollback`
does, is not pinned: it is accepted only as a root-owned kit directory in `/opt/frostline-kits` that an earlier install
unpacked, and its files are not hashed again.) The release key is an ECDSA P-256 key held in
a hardware security module that never exports it; any OpenSSL 1.1 or 3, or LibreSSL (a Mac's `/usr/bin/openssl`), checks it.
No private repository login is required for public releases.

## 3. Install

Check the host without modifying anything first (optional, no `sudo` needed):

```sh
bash ./install-RELEASE.sh --check
```

Then install (about 6 to 12 minutes, mostly Apple's 8.5 GB download and disk write speed):

```sh
sudo bash ./install-RELEASE.sh --yes --keep-prev
frostline setup --status --json
frostline --version
```

- Run with `bash` and `--yes` for non-interactive shells or agents (without `--yes`, the installer pauses for confirmation).
- **Bringing the runtime yourself:** `--import-from PATH` takes Apple's iOS 26.5 runtime from your own copy instead of
  downloading it: [Bring your own runtime](#bring-your-own-runtime). An import-only kit always needs it on a fresh box.
- **Tests:** add your Xcode's XCTest files in the same run with `--xctest-platform DIR` ([TESTING.md](../canon/docs/TESTING.md)).
- **CI runners:** jobs that run as a system service (GitHub, GitLab, Jenkins agents) work as they are.
- **Whose box this is:** the installer sets Frostline up for the account that ran `sudo` (or `--user NAME`). A second account can install for itself on the same machine (not where the store is kept for one account, in an unprivileged container: [One file system](#one-file-system)). The two share one kit, so an install or an update by either asks both to end their devices first, and moves both cores to the new kit. Page merging (`--single-owner`) goes off then: it is for a machine that one person owns. For several people [a team box](team.md#make-a-team-box) is the better way: it shares out the devices and gives each person a port of their own. The core, the apps and their data belong to that account: the state is `~/.local/state/frostline`, the core is a systemd user service with lingering, and its socket is private to you. No service user runs Frostline and no sudoers entry is created (the one system account added, `frostline-extract`, has no login and only unpacks a `.dmg` during setup). **A team box** (`sudo bash install.sh --team`, then `sudo frostline team add NAME` for each person) is several such accounts side by side: every member has their own core, state, apps, devices and `frostline serve` (for their laptop), and one root service, the arbiter, keeps what they share: who is a member (`/etc/frostline/team.json`), how many devices each member and the box may run at once, the forward leases, and the administrators' read-only list of everyone's devices (`frostline team ls --devices`). Details: `canon/docs/ARBITER.md`.
- **Coming from a release with the `frostline` service user (4.38 and older, one person's box):** run the new installer or `frostline update --from KIT` as the person who uses the box, with every device down (`frostline down --all`). The apps and their saved data are copied into your own state (the runtime is downloaded and sealed again for you, as on a fresh box); the old `/var/lib/frostline` and the service user are left untouched for you to delete once you have checked the move. A box with a `frostline-users` group (a 4.38 team install) is refused, changing nothing: install alpha-4.38.33 first (it moves the team to per-member cores), then this release. Going back below this release across the move is not supported.
- Full install logs are written to `/var/log/frostline-install.log`.
- **Install time depends on the disk more than the CPU**: [install timings](numbers.md#install), and [on older kits, by disk](numbers.md#install-on-older-kits).
- The optional packages (`clang-19`/`llvm-19`, `ffmpeg`, `build-essential`) install beside the first launch, and the installer waits for them before its self-test. `tesseract` is optional and not installed: without it `frostline doctor` warns `missing: tesseract (ocr, tap --text)`, and text reading from pixels (`ocr`, `tap --text`) is off; `sudo apt-get install -y tesseract-ocr` turns it on.
- Without an app of your own, two built-in apps launch: `frostline up settings` and `frostline up safari`. Other iOS apps (Contacts, Photos and so on) are not in the runtime and answer not-found.
- You can launch apps immediately after installation. Launches are faster once the background shared cache finishes building (`frostline wait --for cache-ready`).

### One file system

Keep the shared store (`/var/lib/frostline-store`, `/var/lib/frostline-store.a`) and your account's state folder
(`~/.local/state/frostline`) on **one file system**. iOS takes a framework from the shared cache only when the framework's own
file is on the same file system as iOS's loader. The loader is in your state folder, the frameworks are in the store. On two
file systems every device runs without the shared cache: slower starts, and about four times the memory (measured on one lab:
2.3 GB a device without it, 0.6 GB with it). `frostline doctor` says so in its shared cache row, and no build is started.

To see where they are: `df /var/lib/frostline-store ~/.local/state/frostline` must name one file system.

**In an unprivileged container** (Incus, LXD; issue [#3](https://github.com/crowd-volt/frostline/issues/3)) the disk takes no idmapped
mount, which is how several accounts share one store. A first install there keeps the store on the disk for your account alone and says so.
Where Frostline was installed before, `--one-account` asks for it. No second account and no team can be added on such a machine:
[DEV-BOX.md](../canon/docs/DEV-BOX.md), "A container".

### Bring your own runtime

`--import-from PATH` sets the runtime up from a copy you got from Apple. Every kit takes it. The **import-only kit**
(`derive/TOKENS.json` in the kit) takes nothing else: it has no download route, and its installer stops at once
without `--import-from` on a box that has no runtime yet.

`--import FILE` sets it up from a file `frostline setup --export` wrote on another box, such as a CI cache, with no
download. On an installed box this is the only way to import one: the account's own `frostline setup --import` cannot
write the shared store, and it says so (canon/docs/SETUP.md, "Moving a prepared runtime").

On a Mac with Xcode 26.6 or later (arm64), either:

```sh
# A: Apple's download, exported as a folder (Xcode 26.4 and later write *.exportedBundle with Restore/<n>.dmg in it)
xcodebuild -downloadPlatform iOS -buildVersion 23F77 -architectureVariant arm64 -exportPath ~/fl-ios
# B: the iOS 26.5 runtime Xcode already installed (xcrun simctl runtime list shows "iOS 26.5 (23F77)"): copy it as root,
#    without macOS metadata, so the copy holds every file and nothing more
sr=$(xcrun simctl runtime list -j | python3 -c 'import json,sys; print(next(r["runtimeBundlePath"] for r in json.load(sys.stdin).values() if r.get("build") == "23F77"))')
sudo COPYFILE_DISABLE=1 tar --no-mac-metadata --no-xattrs --no-fflags -C "$(dirname "$sr")" -cf ~/fl-ios.tar "$(basename "$sr")"
```

Copy it to the Linux box (`scp -r ~/fl-ios box:/var/tmp/`, or the `.tar`, then `tar -xf fl-ios.tar` there), and install:

```sh
sudo bash ./install-RELEASE.sh --yes --keep-prev --import-from /var/tmp/fl-ios
```

`PATH` may be the export folder, the `.dmg` in it, a `.simruntime`, a folder holding one, or a `RuntimeRoot`. A bare
`RuntimeRoot` lacks the runtime's cache tools, so it gets no shared cache: launches stay uncached (slower, and more
memory per device). A `.dmg` is
unpacked by the kit's 7-Zip as an unprivileged account with no network, so it must be readable by every account
(`chmod a+r`); root copies what it wrote into files of its own.

**What the kit holds of Apple's.** No proprietary Apple program or file, and no file of the runtime. It builds and ships
a few Apple open-source components under their licences (mDNSResponder, the lzfse decoder, the APSL parts of the Darling
core; THIRD-PARTY-NOTICES lists them). About the runtime it holds:
- about 3,500 runtime paths, with sizes, modes and times, in the files that build our overlays. Their hashes are
  placeholders that setup fills in from your copy. So are the names of the trust store's 290 certificates, since each
  name is that file's SHA-256. A test fixture names 2,887 dyld shared cache image paths, 1,739 of them beyond those.
- 302 single file-identity hashes of 55 Apple files, each file's exact set listed in
  `canon/stack/kit/import_only_allow.json`. Six are raw bytes in two Darling core binaries, compiled from Darling's
  pin table: 26.5's dyld_sim and libdyld hashes in both, and the dyld_sim hash of each of the two builds of iOS 27.2 in
  one. Six are in the descriptors of those two builds, which `frostline setup --runtime` sets up beside iOS 26.5 (early).
- the identifiers our patches check before they adapt Apple code: 14 Mach-O UUIDs, symbols, offsets and about 0.3 KB of
  instruction-byte patterns.
- identity values of the simulated devices (`stack/devices/`), measured on Apple's simulator, and recorded test output
  of the runtime (`observed/` folders).

**What is checked.** The import must be exactly the runtime Frostline is tested with. Setup reads every file once and builds the runtime's canonical inventory: path, kind, executable bit, size and
SHA-256 of every entry, and every link's text. That inventory's digest, the runtime's fingerprint, must equal the one the
kit pins (`stack/runtimes/ios-26.5-23F77.json`, `pins.base_layer.inventory_sha256`). Setup also checks the build
(SystemVersion 26.5, 23F77), that every Mach-O file is arm64, and that the copy holds only folders, files and links.
The runtime is then sealed on this machine, and every later `up`, `update` and `doctor` checks it against that seal, as
for a download.

**What it costs** (MEASURED 2026-12-06, on a kit before 4.38.32):
- On the Mac: a hosted macOS 26 runner with Xcode 26.6 downloaded and exported the runtime in 179 s. The export is
  8.5 GB (`Restore/094-56039-099.dmg`, 8,494,282,293 bytes, plus three small plists). A `sudo tar` of the installed
  runtime took 108 s and is 16.9 GB. Both match the pinned fingerprint. Copying to the box takes as long as your network
  needs for 8.5 GB.
- On the box: a fresh 4-vCPU Azure VM with a 128 GB Standard SSD and Apple's domains blocked. The install from the
  export folder took 24m 26s, rc 0. Setup was 23m 44s of that:
  - unpack as the unprivileged account, 397 s;
  - root's copy, 584 s;
  - fingerprint check, 130 s;
  - seal, about 250 s.

  Disk peaked at 32.2 GB used, including the 8.5 GB `.dmg`, which you can delete afterwards. The download route needs no
  Mac step (its install times are in the table below; not measured on this VM size).
- Steps: one command on the Mac, one copy, then the install with `--import-from`, instead of the install alone.

**What is not checked.** No Apple signature is verified: the fingerprint proves the bytes equal the runtime Frostline
was tested with, which came from Apple. When the fingerprint differs, setup cannot say which file differs, because no
list is shipped. It gives the counts and sizes. The usual causes are macOS metadata (`._*` files) or folders a copy
without `sudo` could not read. Copy again with the commands above.

### iOS 27.2 beside iOS 26.5 (early)

iOS 27.2 (build 24B8117) can be set up beside iOS 26.5. It is early: [what does not work on it yet](compatibility.md#ios-272-early). Nothing of it
is downloaded unless you ask for it, and iOS 26.5 stays the iOS of every device that does not name another one.

```sh
sudo bash /opt/frostline/install/install.sh --runtime 27.2   # once per machine; `frostline setup --runtime 27.2` prints this line
frostline up MyApp --runtime 27.2                            # a device on iOS 27.2
frostline up MyApp                                           # a device on iOS 26.5, as without 27.2
```

- **What it takes.** 8.3 GB from Apple, the same way as iOS 26.5, and about 23 GB on the disk, 6 GB more while it is set up. Setup asks for that
  room, and 10 GB that stay free, before it downloads anything. It took 11 minutes on a 16-CPU Arm VM with a fast line, one and a half of
  them the download. Devices that are up stay up meanwhile. Its last minute is a first start for the account that typed the line. Another account of the
  machine has that minute at its own first `up`, or before it with `frostline setup --runtime 27.2`.
- **When it is cut off**, run the same line again. A download goes on where it was; an unpack that was cut off starts
  over from the download that is there. Without a network it tries for up to about a quarter of an hour before it stops. `frostline setup --status`
  names a setup that is not through. Nothing starts on it before it is whole and checked.
- **Both at once.** Two devices can run the two versions side by side: `frostline --device NAME up MyApp --runtime 27.2`. One device can
  also run first the one and then the other.
- **An app's saved data** belongs to one iOS of a device, its keychain items too. The first start on iOS 27.2 begins without the data of iOS
  26.5, which is there again at the next start on 26.5. `state save` takes the data of the iOS that the app ran on last and says which
  one that is, `state restore` puts it back for that iOS, and `state clear` erases the app's data of both.
- **`frostline update`** makes both ready for the new release. When iOS 27.2 cannot be made ready, the update goes on with iOS 26.5 and gives the
  command for the other.
- **Your own copy** goes with `--import-from PATH`, as [above](#bring-your-own-runtime) for iOS 26.5.
- **Take it off again** and get its room back. Your apps, their data and iOS 26.5 stay, and so does what apps saved on
  iOS 27.2, for the next time it is set up. While a device still runs it, nothing is removed and the account of that device is named. When the
  removal is stopped in the middle, iOS 26.5 goes on, and the same line finishes it:

```sh
sudo bash /opt/frostline/install/install.sh --runtime 27.2 --remove
```

### Cloning an Installed Machine (Private Account Only)

A disk snapshot of an installed VM boots ready to run, with the shared cache already built.

**Warning:** An installed disk contains Apple's iOS simulator runtime. Keep snapshots strictly inside your own account: **never** share, publish, or create a public image from an installed disk.

Before taking a snapshot, stop active devices and flush the filesystem:

```sh
frostline down --all --wait
sudo sync && sudo fstrim -a
```

Give any long-lived clone its own SSH host keys and `/etc/machine-id`.

## 4. First Run

```sh
frostline doctor                                # verify machine, runtime, and host tools
frostline up settings                                  # smoke-test with built-in iOS Settings (`safari` also works)
frostline look --raw                                      # inspect visible labels and coordinates
frostline tap "General" --expect-change          # tap by label and assert screen changed
frostline wait --still --ms 500                              # wait until the screen settles (never sleep)
frostline record /tmp/take --seconds 5 --video --min-frames 1
frostline down --wait                                  # stop it and verify clean teardown
```

To run your own app, build it for the **ARM64 iOS Simulator** (`-sdk iphonesimulator -arch arm64`), copy the `.app` (or `.zip` / `.tar.gz`) to the machine, then:

```sh
frostline up ./MyApp.app        # adds the app and starts it, in one step
```

`frostline up ./MyApp.app` is the same as `frostline app add MyApp.app` then `frostline up MyApp`. Use the two-step
form when you want to add an app once and start it by name later.

The first `frostline up` after an install, or after an update that needs a new shared cache, may print
`launching uncached (the shared-cache build has not finished: it has run 1 min 40 s, usually 4 to 6 minutes; ...)`.
It is a note, not an error: the device starts anyway, slower (54 s instead of about 10 s when we measured it on 8 CPUs).
To wait for the build instead, run `frostline wait --for cache-ready` first.

A device build also runs: an `.ipa` or `.xcarchive` from an Xcode archive or export (development, ad hoc
or enterprise). `app add` converts it for the simulator ([INSTALL-CONTRACT.md §1f](../canon/docs/INSTALL-CONTRACT.md)). App Store
downloads are encrypted (FairPlay) and are refused.

## 5. Driving Apps and Connecting Agents

The [quickstart](../canon/docs/ALPHA-QUICKSTART.md) has the everyday commands, [agents.md](agents.md) the agent setup and
[laptop.md](laptop.md) the laptop client.

```sh
frostline look                                         # labels, roles, frames and a verdict (--image adds the picture)
frostline tap "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline tap 200 400                                  # point coordinates (402 x 874 pt on the default iPhone)
frostline type "hello"                                 # type into the focused field (use --secret < file for passwords)
frostline swipe 200 700 200 200 300                    # swipe; final argument is milliseconds
frostline wait "Loading" --gone --timeout 20       # wait on a condition, never sleep
frostline expect --visible "Welcome" --step signed-in  # exit 16 + diagnostics if unmet
frostline logs --native --tail 40                      # app stderr
```

- `frostline help --json` describes every verb, option, exit code and example.
- Agents: use ssh: `claude mcp add frostline -- ssh you@BOX frostline mcp` (the session runs as your account on the box).
  An agent running on the box itself: `claude mcp add frostline -- frostline mcp`.
- Current limits: [canon/docs/ALPHA-KNOWN-ISSUES.md](../canon/docs/ALPHA-KNOWN-ISSUES.md).

## 6. Updating & Troubleshooting

To move to the newest release, run `frostline down --all` in each account that uses Frostline, then `frostline update`. It says which version comes and asks once (off a terminal it needs `--yes`), downloads it, checks it against the release key, and upgrades in place; `frostline update --rollback` goes back. An update while a device is still up is refused and names the device. Apps and their data are kept. Up to 0.3.0, `frostline update` asks for `--from`: run the install line again there (`curl -fsSL https://frostline.sh | bash`).

To move to a kit you choose, update from your admin account without `sudo`. `HEX` is the kit's sha256 from the new release's
`SHA256SUMS` on the release page, never a hash of the file you downloaded: that would only compare the file with itself.

```sh
frostline update --from ./frostline-kit-NEW.tar --sha256 HEX
frostline update --rollback                            # revert to the previous kit
```

An update without enough free space is refused before anything changes: it names the space it needs (up to about 19 GB), the space there is, and the command that frees what Frostline keeps. Only the disk that holds `~/.local/state/frostline` is asked. Every launch asks to find 10 GB free there; under that, `frostline up` lists what can go by name and size, and names `frostline gc --free-to 12`. That lists old shared caches and records of ended sessions, removes nothing, and ends with the command that does. Neither the command nor a rollback needs free space itself.

When something breaks:

```sh
frostline autopsy                                      # explain the last failed launch
frostline doctor                                       # check host requirements, kit health and tools
frostline report                                       # pack scrubbed logs into a .tar.gz
```

Open a GitHub issue with the steps you ran and the scrubbed `frostline report` archive (review it first if your app held sensitive data). For security vulnerabilities, see [SECURITY.md](../SECURITY.md) instead of opening a public issue.

## 7. Uninstall

On a team box, take the team apart first. Each removal ends what that person runs here; homes and saved data stay. Yours comes last and
ends your own login on this machine too, `ssh` and `tmux` with it: log in again for what follows. The last line takes
back what the team changed on the machine (`/proc` hidden between accounts and its line in `/etc/fstab`, limits on memory for the accounts
together, bounds on shared memory, which hold until the next boot), and leaves every line that somebody else wrote. One thing it cannot
give back: when your own `/proc` line had a `hidepid=` or `gid=` before the machine became a team box, the team's took their place. Write
them again after it:

```sh
sudo frostline team ls                           # who is on it; the next two lines for each of them, yourself last (then log in again)
sudo bash /opt/frostline/install/install.sh --uninstall --user NAME
sudo frostline team remove NAME --force
sudo python3 -I -B /opt/frostline/stack/tools/frostline_nsd.py team-off      # once, when nobody is left
```

Then, and on a one-person box, from the account Frostline was installed for:

```sh
sudo bash /opt/frostline/install/install.sh --uninstall   # stops your devices, removes your Frostline user units
```

It names what it leaves: the shared parts below. While another account has Frostline here, stop at this line: the rest is theirs too ("While another account keeps Frostline" below has the few lines that are yours alone). To remove the shared parts as well (this deletes your apps and their saved data):

```sh
# one unit per call: `systemctl disable` refuses a whole list when one name is missing (frostline-ksm: --single-owner only)
for u in frostline-nsd.socket frostline-nsd-root.socket frostline-nsd.service frostline-ksm.service \
  $(sudo find /etc/systemd/system -name 'frostline-store@*.service' -printf '%f\n' | sort -u); do   # one for each account that had Frostline
  sudo systemctl disable --now "$u" 2>/dev/null; done
sudo systemctl kill frostline-nsd.service      # the holder process the namespace service leaves running on a stop
for t in frostline_cloud frostline_local; do sudo nft delete table inet $t 2>/dev/null; done   # its rules for devices; `frostline_forward` goes the same way
[ ! -e /etc/systemd/system/frostline-ksm.service ] ||   # --single-owner: page merging back to the box's own settings
  sudo python3 -I -B /opt/frostline/stack/tools/frostline_ksm.py disable --no-persist
for m in $(systemctl list-units --no-legend --plain 'var-lib-frostline*.mount' | awk '{print $1}'); do sudo systemctl stop "$m"; done
sudo rm -f /etc/systemd/system/frostline-nsd.socket /etc/systemd/system/frostline-nsd-root.socket \
  /etc/systemd/system/frostline-nsd.service /etc/systemd/system/frostline-ksm.service
sudo find /etc/systemd/system -name 'frostline-store@*.service' -delete      # the files, and links whose file went earlier
sudo rm -f /etc/systemd/system/user-.slice.d/90-frostline-private-usage.conf \
  /etc/systemd/system/user@.service.d/90-frostline-private-usage.conf \
  /etc/systemd/system/session-.scope.d/90-frostline-private-usage.conf /etc/dbus-1/system.d/frostline-private-usage.conf
sudo systemctl daemon-reload                     # user slices, managers and sessions count their usage again
sudo busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig   # process lists for every account
sudo sysctl -w net.ipv4.ip_unprivileged_port_start=1024 >/dev/null   # a box set up by a kit before 0.1 opened ports 80-1023; deleting its file alone keeps them open until a reboot
sudo rm -f /etc/sysctl.d/*frostline*.conf && sudo sysctl --system >/dev/null   # after it: your own setting, if any, wins
sudo rm -rf /etc/frostline /opt/frostline /opt/frostline-kits /opt/frostline-toolchain /var/lib/frostline /var/lib/frostline-store \
  /var/lib/frostline-store.a /var/lib/frostline-store.d /var/lib/frostline-store.locks /var/lib/frostline-store.roots /var/log/frostline-install.log* /usr/local/bin/frostline \
  /usr/local/lib/frostline /run/frostline-nsd /run/frostline-install.d /run/frostline-install.lock /run/frostline-forward.lock
sudo rm -rf ~/.local/state/frostline           # parts of it are read-only, so even your own state needs sudo
sudo userdel frostline-extract
sudo loginctl disable-linger "$USER"             # skip this if you used lingering before Frostline
```

### While another account keeps Frostline

After your uninstall line, these take away what was yours alone. The others' devices, apps and shared parts stay as they are:

```sh
sudo python3 -B /opt/frostline/stack/tools/frostline_store.py detach --uid "$(id -u)" --for-good   # your read-only view of the store
sudo systemctl disable --now "frostline-store@$(id -u).service"      # and what makes it again at each boot
sudo rm -f "/etc/systemd/system/frostline-store@$(id -u).service" && sudo systemctl daemon-reload
sudo rm -rf ~/.local/state/frostline           # your apps and their saved data
sudo loginctl disable-linger "$USER"           # skip this if you used lingering before Frostline
```

### What stays

`/opt/frostline-toolchain` is the root-owned copy of the compiler toolchain that `--toolchain DIR` made. An install without
`--toolchain` keeps the copy already there; to change it, install again with `--toolchain DIR`.

The Ubuntu packages the installer added (`binutils`, `python3-pil`, `python3-numpy`, `clang-19`, `llvm-19`, `ffmpeg`,
`build-essential`, `libllvm19`, `libdrm2`) stay; remove them with `apt` if nothing else uses them.

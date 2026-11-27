# Security Policy

## Reporting a Vulnerability

**Please do not open a public issue for a security vulnerability.**

Report security issues privately through GitHub's **Private Vulnerability Reporting** (the **Security -> Report a vulnerability** action on this repository). Include:

- Your Frostline version (`frostline --version`) and host environment (`uname -a`, OS release).
- Clear steps to reproduce and the impact you observed.
- Sanitized diagnostics only. Do **not** send credentials, tokens, private keys, or third-party data. `frostline report` scrubs typed secrets from logs, but review the archive before sharing it.

Frostline is alpha software. Its privileged installer and helper scripts have undergone internal security reviews, but it has **not** had an independent external security audit.

## What the Installer Does as Root

Read `install-*.sh` before running it. `sudo bash ./install-RELEASE.sh --yes` performs the following host changes:

1. **Preflight checks:** verifies ARM64 with ARMv8.4 `ilrcpc` + `jscvt` (plus `atomics`, `asimdrdm`, `lrcpc`), Ubuntu 24.04 arm64, kernel 6.8+ with the `PROCMAP_QUERY` ioctl (Linux 6.11+), 4 KiB pages, at least 2 CPUs, an 8 GiB machine or larger (`MemTotal >= 7400 MiB`; warns below 12 GiB), at least 45 GB free disk for a first install, Python 3.10+, and `systemd` as PID 1.
2. **Packages (`apt-get`):** installs `python3`, `git`, `xz-utils`, `zstd`, `curl`, `ca-certificates`, `iproute2`, `util-linux`, `binutils`, `python3-pil`, and `python3-numpy`; optionally installs `mesa-vulkan-drivers`, `libllvm19`, `clang-19`, `llvm-19`, `llvm-19-dev`, `ffmpeg`, and `build-essential` in the background.
3. **Kernel sysctl:** writes `/etc/sysctl.d/60-frostline.conf` raising `fs.inotify.max_user_watches`, `vm.max_map_count`, and `kernel.pid_max` if below required floors.
4. **Service user:** creates a dedicated system account `frostline` (no login shell, home under `/var/lib/frostline/home`, `loginctl enable-linger`). Apps and simulator processes run as this user.
5. **Sudo policy (`/etc/sudoers.d/frostline`):** validated with `visudo -c` and atomically replaced:
   - Allows the `frostline` service user to invoke five narrow root helpers from `/opt/frostline/stack/tools/`: `killrun.py` (PID-scoped teardown), `frostline_mount.py` (restricted to explicit mount/image/forward-guard check verbs — guard unit removal lives in a separate installer-only script `frostline_guard_uninstall.py` that is not in sudoers), `frostline_nsguard.py` (launch namespace isolation), `stallsnap.py`, and `sigtrace.sh`.
   - Preserves an explicit allowlist of per-call `FROSTLINE_*` environment switches across `sudo` (never path, binary, or machine-policy overrides).
   - Allows the installing administrator (or members of `frostline-users` with `--team`) to run `/opt/frostline/bin/frostline` as `frostline` and `frostline_mount.py forward-run` without a password. Pass `--no-admin-rule` to omit the administrator entry.
6. **Kit and state directories:** unpacks the kit read-only under `/opt/frostline` (owned by `root:root`) and stores runtime caches, apps, and run records under `/var/lib/frostline`. The installer refuses any `--state` path whose parent directories are not all root-owned and writable only by root.
7. **Systemd units:** installs the daily garbage-collection timer (`frostline-gc.service` / `frostline-gc.timer`), boot runtime-image mount (`frostline-image.service`), and device-address forward guard (`frostline-forward-guard.service`, monitor, refresh, and timer; removable via `sudo bash ./install-*.sh --uninstall`).
8. **Apple runtime setup (no root):** runs `frostline setup` as the `frostline` user (see below).

## Trust Boundaries

- **Dedicated machine / single trust domain:** Frostline is designed for a single user or a mutually trusting team on a dedicated VM you control. It is **not** a multi-tenant service or a sandbox for untrusted code. With `--team`, per-member separation (devices, apps, run outputs) is workflow bookkeeping, **not** a security boundary against a hostile member.
- **Service user (`frostline`) and extension/launcher seam:** iOS simulator apps execute as Linux processes under the `frostline` service user. Inside the compatibility layer, iOS sandbox and code-signing checks answer "allowed" — apps are **not** confined by the iOS sandbox, and they can reach the network like any host process. Launch-time hardening (the `frostline_nsguard.py` namespace/socket guard, launch-client write boundary, and nftables device-address forward guard) is defense-in-depth covered by unit tests, not an externally audited hostile-code boundary. Do not run untrusted apps on a machine holding sensitive data.
- **Script sandbox (`frostline run`):** Frostline runs JavaScript and TypeScript in a fresh native Goru worker for each script. The worker needs Linux 6.7 or newer with Landlock ABI 4 (landlock in the `lsm=` boot list, the Ubuntu 24.04 default), seccomp, and a systemd user manager with delegated cgroup v2 CPU, memory and task controllers. It needs no user namespace, setuid helper or AppArmor profile, so it runs for every member of a stock Ubuntu 24.04 host with `kernel.apparmor_restrict_unprivileged_userns=1`. Code mode is on by default; an administrator disables it by writing `off` to `/etc/frostline/run` (`install.sh --no-code-mode` does), and `on goru` there turns it on explicitly. Setup failures refuse execution (`sandbox-unavailable`); there is no unconfined fallback, and `frostline doctor --host`, run as a member, starts the contained worker as that member and names the fix. The caller verifies the worker against the kit SHA-256 pin and executes that verified descriptor in a transient systemd scope, under a hard CPU limit (30 CPU seconds by default), with no_new_privs from exec, a parent-death SIGKILL, an empty environment apart from the Go runtime limits, and only its private broker socket and output pipes. The scope enforces the wall deadline, 1 GiB RAM with zero swap, 64 tasks and a one-CPU quota. Before it reads script input the worker makes itself non-dumpable and applies Landlock and seccomp to every thread. Landlock handles every filesystem right with no rule (no path can be read, listed, written, created or executed) and TCP bind and connect, and confines ptrace to the worker. seccomp is a strict allowlist with default EPERM: memory, futexes, sleeping, signals to itself, its poller, read, write and close on descriptors it already holds, threads and exit. Everything else is refused, including every call that takes a path (so no stat, readlink, xattr, statfs or chdir probe of the host or of /proc), sockets, exec and new processes, namespaces and mounts, ptrace, scheduler and personality changes, System V and POSIX message-queue IPC, keyrings, BPF, perf events, io_uring and AIO, inotify, sync, and every prctl option except naming its memory and reading its own state (so it cannot clear the parent-death signal or become dumpable again). System calls newer than the policy answer ENOSYS. Before anything else the worker closes every inherited descriptor above stderr except its runtime poller's own, and it caps its core size at 0, its data at 1 GiB and its open files at 64. On Landlock ABI 6 (Linux 6.12) and newer, Landlock also scopes signals and abstract Unix sockets to the worker. On ABI 4 and 5 those two are refused by seccomp alone, and doctor warns.
- **Apple runtime verification:** `frostline setup` downloads Apple's iOS 26.5 simulator runtime (~8.5 GB) directly from Apple (`gdmf.apple.com`, TLS-pinned to Apple's Root CA SHA-256, and `updates.cdn-apple.com`) without root or an Apple ID, verifies the full archive SHA-256, decrypts in memory, and checks all 524,052 extracted files (727,863 manifest entries) against the kit's pinned SHA-256 manifest before sealing the layer read-only. Any disk snapshot of an installed machine contains Apple's runtime: keep snapshots private to your own account and never publish or share them.
- **Root-helper boundary:** Only the five narrow helper scripts in `/etc/sudoers.d/frostline` are callable as root by the service user. Run Frostline on an isolated VM that holds no unrelated credentials or secrets.

## Out of Scope

- Denial of service caused by an app consuming host CPU, memory, or disk up to configured limits.
- Security bugs inside third-party apps you choose to run.
- Host packages or services you install independently of Frostline.

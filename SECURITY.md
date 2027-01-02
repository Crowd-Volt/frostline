# Security Policy

## Reporting a Vulnerability

**Please do not open a public issue for a security vulnerability.**

Report it privately, either way:

- by e-mail to **security@frostline.sh**, or
- on GitHub with private vulnerability reporting: [open a private report](https://github.com/crowd-volt/frostline/security/advisories/new)
  (**Security**, then **Report a vulnerability**). Only you and the maintainers can read it. You need a GitHub account.

Include:

- Your Frostline version (`frostline --version`) and host environment (`uname -a`, OS release).
- Clear steps to reproduce and the impact you observed.
- Sanitized diagnostics only. Do **not** send credentials, tokens, private keys, or third-party data. `frostline report` scrubs typed secrets from logs, but review the archive before sharing it.

## What Happens After You Report

Frostline is maintained by a small team. These are the times we hold ourselves to; a holiday or a large release can stretch
them, and when it does we tell you.

1. **Acknowledgement within 3 working days.** You get a reply from a person, not an autoresponder, saying who is handling the
   report.
2. **Assessment within 10 working days.** We tell you whether we can reproduce the issue, how severe we think it is, and which
   releases it affects. If we think it is not a vulnerability, we say why, and you are free to disagree and send more detail.
3. **A fix.** A confirmed issue is fixed in the next alpha release. A severe one (another account's data, root, or a device
   escaping to the host) gets a release of its own as soon as the fix is ready. We send you the fix to test before it ships if
   you want to.
4. **Disclosure.** We ask you to keep the details private until a release with the fix is out, or 90 days after your report,
   whichever comes first. If a fix needs longer, we ask you before the 90 days end and explain why; if we cannot agree, you may
   publish. When the fix ships we publish an advisory on this repository ([its advisories](https://github.com/crowd-volt/frostline/security/advisories)): what the issue was, which releases it affects, the
   release that fixes it, and credit to you by the name you choose (or none). We request a CVE for an issue that affects users.

We will not take legal action against research done in good faith under this policy: on boxes, accounts and devices that are
yours or that you have permission to test, without reading or changing other people's data, and without degrading a service
other people use. If you are unsure whether something is in bounds, ask first at the address above.

## Scope and Support

In scope:

- Multi-user (team) boxes: one member reaching another member's core, devices, state, runs or serve.
- The guest/host boundary: an app in a device reaching the host, the core, or another account beyond what "Trust Boundaries" below says is open.
- The laptop client and `frostline serve` token path: invite redeem, login, the pinned serve key, and any way to use a token or key without being its owner.
- The installer and the root namespace service (`frostline-nsd`).

Supported versions: the latest alpha release only. Older alphas get no fixes.

There is no bug bounty.

Frostline is alpha software. Its privileged installer and helper scripts have undergone internal security reviews, but it has **not** had an independent external security audit.

## What the Installer Does as Root

Read `install-*.sh` before running it. `sudo bash ./install-RELEASE.sh --yes` performs the following host changes:

1. **Preflight checks:** verifies ARM64 with ARMv8.4 `ilrcpc` + `jscvt` (plus `atomics`, `asimdrdm`, `lrcpc`, `sha2`), a kernel with Landlock ABI 6 (Linux 6.12+) and the `PROCMAP_QUERY` ioctl (Linux 6.11+), 4 KiB pages, at least 2 CPUs, an 8 GiB machine or larger (`MemTotal >= 7400 MiB`; warns below 12 GiB), at least 45 GB free disk for a first install, Python 3.12+, and `systemd` as PID 1. A distribution other than Ubuntu 24.04 gets a warning, not a refusal (the CPU and kernel checks above do refuse).
2. **Packages (`apt-get`):** installs `python3`, `git`, `xz-utils`, `zstd`, `curl`, `ca-certificates`, `iproute2`, `util-linux`, `binutils`, `python3-pil`, and `python3-numpy`; optionally installs `mesa-vulkan-drivers`, `libllvm19`, `clang-19`, `llvm-19`, `llvm-19-dev`, `ffmpeg`, and `build-essential` in the background.
3. **Kernel sysctl:** writes `/etc/sysctl.d/60-frostline.conf` raising `fs.inotify.max_user_watches`, `fs.inotify.max_user_instances`, `vm.max_map_count`, and `kernel.pid_max` if below required floors. Frostline changes no privileged-port setting: the namespace service binds a device's forward listener as root. An install over an older kit removes that kit's `/etc/sysctl.d/62-frostline-ports.conf` (which let every account bind ports 80 to 1023) and sets `net.ipv4.ip_unprivileged_port_start` back to 1024. The account's view of the shared runtime store (`frostline_store.py attach`, at install and at every boot) turns file leases off, box-wide (`fs.leases-enable = 0`, not persisted in a file: the view's boot unit sets it each time): the view shows the store's files as the account's own, and the owner of a file can lease it, which makes every other open of that file wait. A program on the box that relies on leases loses them: Samba with `kernel oplocks = yes`, the kernel NFS server's delegations (knfsd takes them as leases), and any program that calls `fcntl(F_SETLEASE)` (it gets `EINVAL`). A lease taken before the first `attach` stays until it is broken or its holder ends; `frostline_store.py check` names each one still held on the store's file system, with its pid (`attach` says so too), and a reboot clears them. Frostline never turns leases back on: on a box with no view left (after the last account's `frostline_store.py detach`), `sysctl -w fs.leases-enable=1` undoes it. The view also shows root's files in the store to every account; the store keeps nothing private, and `check` fails on any store file that other accounts cannot read, except the two receipts the kit pins at mode 0600 (`derived/coreglyphs/receipt.json` and `derived/extra-fonts/receipt.json`, digests of the runtime's font files).
4. **The account:** no service user runs Frostline. (The installer adds one system account, `frostline-extract`, with no login and no home; setup runs only 7-Zip as it, on a `.dmg` you give it.) The installer runs for the person who invoked `sudo` (or `--user NAME`), turns on lingering for that account (`loginctl enable-linger`) and creates that account's own state folder, `~/.local/state/frostline` (mode 0700, the account's own). The core, the apps and the simulator processes all run as that account.
5. **No sudo policy:** the installer writes no `/etc/sudoers.d` file, no root helper allow-list and no environment pass-through, and nothing Frostline runs afterwards needs `sudo`. On a box from an earlier release (a `frostline` service user, `/etc/sudoers.d/frostline`, `/etc/frostline/callers.json`) the installer removes those rules and the old system units, then copies the apps and their data into the account's own state (the old state folder and the service user are left in place for you to delete; every device must be down first). A 4.38 team box (the group `frostline-users`) is refused before any change: alpha-4.38.33's installer moves it to one core, one state and one serve per member, then this release installs.
6. **Kit and state directories:** unpacks the kit read-only under `/opt/frostline` (owned by `root:root`) and keeps the runtime cache, apps and run records in the account's own state. The installer refuses a kit prefix whose parent directories are not all root-owned and writable only by root. It writes `/etc/frostline/home` (the kit prefix, root-owned, 0644) and `/etc/frostline/core-switch.lock` while a switch is in progress. One installer runs at a time: it holds `/run/frostline-install.d/lock`, in a folder only root can enter (mode 0700), because any account that could open the lock could hold it and make every install and update refuse. Root also writes `/etc/frostline/store` (the shared store's path, 0644) and, on a machine whose disk takes no idmapped mount (an unprivileged container), `/etc/frostline/store-owner` (0644): the store's files are then that one account's on the disk, in a folder only root can enter (0700), and the account reaches them only through a read-only mount. The administrator's own switches are `run`, `ksm`, `probe-origins`, `update-look` (`off` stops the daily question to GitHub which release is the newest), `connect-host` (the host name that the connect hints print) and, on a team box, `serve-listen`. A team box adds `team.json` (members, serve ports and device slots; `canon/docs/ARBITER.md`) and, once a 4.38 team box has been moved, `team-migration.done.json` (root-only, 0600: what moved where, and where the old state is, which the installer reads only to keep that folder closed to every account but root). A box upgraded from an earlier release may still hold an empty `linger/` folder and a `serve-ports.lock` that nothing reads any more. An administrator may also write `cpu-burst` and `ksm-team` (each off until written), `pool/warm-pool`, the warm pool's policy `N [IDLE_MIN]` (without it, one standby on a personal box with at least 12 GiB of memory, none on a smaller or a team box; `0` turns it off). The namespace service binds the `pool` folder read-only into each account's namespace rather than copying it, so a change takes effect at the next `down` with no restart. A caller's `FROSTLINE_WARM_POOL` may only lower this policy for that caller's own refills (a smaller size, fewer idle minutes, or `0` for off); a larger value is clamped to the policy, and the `down` reply's `warm_pool.pool.from` names the source that won.
7. **Systemd units:** installs the core as a systemd *user* unit pair (`/etc/systemd/user/frostline-core.socket` and `.service`, plus `frostline-serve.service`, the MCP and forward brokers, and the daily `frostline-gc` timer), enabled for the account. The socket is `$XDG_RUNTIME_DIR/frostline/core.sock` (folder mode 0700, socket mode 0600, owned by the account): only the account's own processes can open it, and the core admits a connection only when its peer is the same user, has no `NoNewPrivs` thread and is not in the cgroup of a device or of the process that relays for one (`device conditions`). The `frostline agent-device` front on loopback admits a TCP connection by the same rules for each process of the account that holds its socket and that the account can read, requires the socket to have been made in one of their cgroups, and requires the launch's secret; a holder the account cannot read (a non-dumpable process, or one `hidepid` hides) is not judged, so its boundary is the account, the socket's cgroup and the secret. The core unit has `MemoryMax=3G`, `TasksMax=2496` and a watchdog. The system units are the root namespace service (`frostline-nsd.socket`, `frostline-nsd-root.socket`, `frostline-nsd.service`) and each account's store-view mount unit. `sudo bash ./install-*.sh --uninstall` removes the account's units and the lock; the kit and the state stay.
8. **Apple runtime setup (as root, into the shared store):** `frostline_store.py build` runs `frostline setup` as root, in a mount namespace of its own, and writes the runtime, its derived inputs and the machine record into the shared store (`/var/lib/frostline-store`, named in `/etc/frostline/store`), which each account's namespace mounts read-only. The download from Apple, its decryption and the unpacking described under "Apple runtime verification" below therefore run as root; only 7-Zip on a `.dmg` you name (`--import-from`, `--runtime-tools-dmg`) runs as `frostline-extract`. `install.sh --no-setup` skips this step.

## Trust Boundaries

- **Dedicated machine / single trust domain:** Frostline is designed for one person (or one CI job) on a dedicated VM you control. It is **not** a multi-tenant service or a sandbox for untrusted code. The core runs as your own account and answers only your account's processes; other accounts on the box cannot reach it, and neither can an app running inside a device. What your *other* processes can do is what you can do: any process of yours that is not sandboxed (no `NoNewPrivs`) and not in a device's cgroup can drive your devices, exactly as it could drive anything else of yours. **Team boxes** are several of these side by side, not one core with rules: each member is a Unix account with its own core, state, devices and serve, and the operating system separates them (uids, home folders, the core's socket in the member's own 0700 runtime folder, user slices). The one shared piece is the arbiter, a root service (the namespace service's operations; `canon/docs/ARBITER.md`) that takes every member's identity from the kernel, never from a message: it decides who is a member, caps the devices each member and the box may run (a fair-share count, not a boundary: a member can step around it, and each member's user-slice memory and task ceilings are the hard bound), holds the forward leases and the nft guard that keeps one member from squatting another's device address, and lets an administrator list (read-only) every member's devices. Members are separated like shell accounts on a shared host: **not** against a member who has a kernel exploit or root, and members share the box's CPU, memory (per-member slice ceilings aside), disk and network. Hard separation between people still means a VM each.
- **Network reach of `frostline serve`: public exposure is not supported.** Supported routes are loopback (also through an ssh tunnel), a tailnet, and a VPN or private network you control. A team box's serves listen on the tailnet address, else loopback, or on the one private address an administrator writes to `/etc/frostline/serve-listen`; they refuse a public one. The reason public exposure is unsupported is that no threat model for the pre-authentication surface has been reviewed: the TLS 1.3 and HTTP/2 stack, the invite redeem and client download routes, and the connection and rate limits, which only mitigate. A private address (10.x, 172.16 to 31.x, 192.168.x) is not proof that the serve is unreachable from the internet: on a cloud VM it can be reached through 1:1 NAT or a load balancer when the cloud firewall allows the port, and `serve` treats it as not exposed. Keep the serve's port closed in the cloud firewall (or security group) and use the tailnet, a VPN or an ssh tunnel. Do not give a serve a public address, forward a public port to it or publish it through a public tunnel. `frostline serve --i-understand-public` exists for lab use. Whatever the route, a laptop accepts only the serve key pinned in its invite; `--address` on login, or the port in the install line's URL, changes the address and never the key.
- **Apps run as you, behind a launcher:** iOS simulator apps execute as Linux processes under your account. Inside the compatibility layer, iOS sandbox and code-signing checks answer "allowed": apps are **not** confined by the iOS sandbox, and they can reach the network like any host process. What keeps an app away from your files and the core is the launch-time hardening (a namespace of its own that shows a short list of the machine's `/run` and `/dev` and hides the home folder, the launch-client write boundary, and a system-call filter on every device process: the calls a device makes are allowed, mounts, namespaces, BPF, perf events, keyrings, ptrace, module loading, io_uring and the kernel log are refused, and calls outside the policy answer ENOSYS), which is defence in depth covered by unit tests, not an externally audited hostile-code boundary. Do not run untrusted apps on a machine holding sensitive data.
- **Apps of one account are not separated from each other:** the boundary Frostline holds is the account, and on a team box the member. One member's apps and devices cannot reach another member's screens, surfaces, state or runs (measured on a team box, with a probe app in one member's device against another member's running device); what members can still see of each other, such as process command lines and `--env` values, is listed under Team Boxes below. Inside one account, apps are separated only by what each device is shown of the account's state, as follows. An app can read its own device's screen file (`/frames/display.rgba`). Of the account's Frostline state (`/var/lib/frostline`, which the device sees under `/Volumes/SystemRoot`) a device is shown only its own folders, runs, staged app and saved data, and the content every device reads the same way (the runtime cache and shared caches); another device's folders, runs and launch secrets are not there. Two limits remain: devices that run at once under one saved-data name share that saved data (a launch without `--device` and `--device auto` use `default`; give each its own `--device NAME`), and the device's mount table (`/proc/self/mountinfo`) lists the names of other devices' mounts, which it cannot open. Launch secrets (`up --secret-env`) stay in that state only briefly, in the launch's own folder (`secrets/<launch>/`), until the device's runner reads them and deletes the file; Frostline passes them only to the app they are for, as its environment; do not count on that environment being hidden from the account's other apps. As far as we know, Apple's Simulator does not separate apps either: its apps run as the Mac user, outside the iOS sandbox (not measured here). Keep apps you do not trust out of an account whose other apps or runs hold anything they should not see.
- **A private device (`up --private FILE`) is no boundary against your own account:** the core refuses every call on it that lacks its key, whatever the verb and wherever the call comes from (a shell, a page through `serve`, an agent's script or tool), and names it to none of them. It holds a SHA-256 of the key, puts neither in an answer, a log or a run's record, and keeps the device private after `down`, until its saved data is erased. That keeps out the account's other pages, scripts and mistakes. It does not keep out a program that runs as the account and is not sandboxed: such a program can read the key's file, the device's saved data and its screen file. A Frostline older than the one that made a device private knows nothing of it and opens it to every call: erase a private device before you go back to such a release.
- **Script sandbox (`frostline run`):** Frostline runs JavaScript and TypeScript in a fresh native Goru worker for each script. The worker needs Linux 6.7 or newer with Landlock ABI 4 (landlock in the `lsm=` boot list, the Ubuntu 24.04 default), seccomp, and a systemd user manager with delegated cgroup v2 CPU, memory and task controllers. It needs no user namespace, setuid helper or AppArmor profile, so it runs for every member of a stock Ubuntu 24.04 host with `kernel.apparmor_restrict_unprivileged_userns=1`. Code mode is on by default; an administrator disables it by writing `off` to `/etc/frostline/run` (`install.sh --no-code-mode` does), and `on goru` there turns it on explicitly. Setup failures refuse execution (`sandbox-unavailable`); there is no unconfined fallback, and `frostline doctor`, run as a member, starts the contained worker as that member and names the fix. The caller verifies the worker against the kit SHA-256 pin and executes that verified descriptor in a transient systemd scope, under a hard CPU limit (30 CPU seconds by default), with no_new_privs from exec, a parent-death SIGKILL, an empty environment apart from the Go runtime limits, and only its private broker socket and output pipes. The scope enforces the wall deadline, 1 GiB RAM with zero swap, 64 tasks and a one-CPU quota. Before it reads script input the worker makes itself non-dumpable and applies Landlock and seccomp to every thread. Landlock handles every filesystem right with no rule (no path can be read, listed, written, created or executed) and TCP bind and connect, and confines ptrace to the worker. seccomp is a strict allowlist with default EPERM: memory, futexes, sleeping, signals to itself, its poller, read, write and close on descriptors it already holds, threads and exit. Everything else is refused, including every call that takes a path (so no stat, readlink, xattr, statfs or chdir probe of the host or of /proc), sockets, exec and new processes, namespaces and mounts, ptrace, scheduler and personality changes, System V and POSIX message-queue IPC, keyrings, BPF, perf events, io_uring and AIO, inotify, sync, and every prctl option except naming its memory and reading its own state (so it cannot clear the parent-death signal or become dumpable again). System calls newer than the policy answer ENOSYS. Before anything else the worker closes every inherited descriptor above stderr except its runtime poller's own, and it caps its core size at 0, its data at 1 GiB and its open files at 64. On Landlock ABI 6 (Linux 6.12) and newer, Landlock also scopes signals and abstract Unix sockets to the worker. On ABI 4 and 5 those two are refused by seccomp alone, and doctor warns.
- **Apple runtime verification:** root's store build (item 8 above) downloads Apple's iOS 26.5 simulator runtime (~8.5 GB) directly from Apple, with no Apple ID. iOS 27.2, which comes only when somebody asks for it, takes the same way. It asks `gdmf.apple.com` for the archive's address and its decryption key over TLS that trusts Apple's root certificate alone (the kit pins its SHA-256; no system certificate authority is accepted for that host), and accepts the answer only if its URL prefix, size and measurement match what the kit pins. The archive itself comes from `updates.cdn-apple.com` over TLS checked against the system's certificate authorities. What is verified when: the size and measurement pins before the download starts; on the streaming route, an HMAC on every AEA header, cluster and segment, keyed from the gdmf key, before that segment is decrypted or decompressed; and the whole-archive SHA-256 only once the stream ends. So on the streaming route root's decoders (LZFSE, LZMA, AppleArchive and, on the one-pass route, APFS) parse the archive before its whole-archive hash is compared. gdmf gives that key to anyone who asks, so the HMACs show the archive is intact, not that Apple sent it: a party that can present a certificate the system trusts for `updates.cdn-apple.com` can serve an archive whose HMACs are valid, and root's decoders parse it before the whole-archive hash refuses it. Nothing from such an archive is installed (the hash, then the manifest or the fingerprint, refuse it); what remains is a bug in one of those decoders, running as root. The file route checks the whole-archive SHA-256 before it decrypts. Either way, all 524,052 extracted files (727,770 manifest entries) are checked before the layer is sealed read-only: against a SHA-256 manifest where the kit pins one, and in the public kit, which carries no such list, against one pinned digest over the path, kind, size and SHA-256 of every entry (the fingerprint, `canon/docs/SETUP.md`). The key lives in memory only. Any disk snapshot of an installed machine contains Apple's runtime: keep snapshots private to your own account and never publish or share them.
- **No sudo at run time:** the installer leaves no setuid helper and no sudoers entry, and neither the core nor the front calls `sudo`. The only root service is the namespace service (`frostline-nsd`), which prepares each account's mount namespace, enforces team slot caps, and holds forward leases (`canon/docs/LAUNCHER.md`, `canon/docs/ARBITER.md`). Run Frostline on an isolated VM that holds no unrelated credentials or secrets.

## Team Boxes: What Members Can See of Each Other

A team box separates members the way any shared Linux host separates shell accounts. That holds for what a member **does**:
no member can reach another member's core, devices, state, runs, recordings, screens, apps or serve, or start, stop or drive
anything of theirs. It does **not** hold for what a member can **see** about the others, or for services a member runs on loopback.
Measured on a team box with one member as the victim and another as the observer (`canon/valtools/common/xaccount.py`, a
check in the repository), this is what is open, and what has been closed:

- **Processes and command lines**, closed on team boxes. Making a team box (and every install on one) mounts `/proc` with
  `hidepid=invisible,gid=frostline-proc`: a member lists and reads only its own processes, never another member's apps, run folders
  or the launcher's arguments. The `frostline-proc` group has no member and no process holds it, not even the core: the core asks the
  namespace service about its own processes the mount hides from it. The mount changes at once, with devices up or not, and nothing
  restarts; `team box` says so when it could not. Every device, on any box, has a procfs of its own with `hidepid=invisible`: app
  code inside a device sees only the processes of its own device's sandbox, never another account's, a sibling device's or the
  host's (the runtime names its own server by a pidfd, not by `/proc`). On a personal box the host's `/proc` is left as the
  host has it: other host accounts can still list its processes.
  Launch secrets (`up --secrets` with `--secret-env` or
  `--secret-arg`) are never on a command line. They travel in 0600 files the launcher reads and deletes; a launch without
  DisplayHost carries them instead in the app loader's own environment, which only the owner can read, and the loader wipes the
  `--secret-arg` values from it before the app starts. A `--secret-env` value reaches the app only as its environment, which
  other accounts cannot read. A `--secret-arg` value reaches the app's own arguments, while every Linux command line in the
  launch chain holds a placeholder (earlier releases put these values on the command line, readable by every account). A launch
  with secrets runs its app chain with a core limit of 0, so it leaves no Linux core file. A value the app prints itself, on
  stdout or stderr or in its own crash files, is not scrubbed as a known value (only the shape rules for secret-like text
  apply): it is in the run folder (`stderr.log`, which the CI example uploads) and in `frostline report`. A `test flow` step
  that fails within 180 s of a launch, or with the app gone or not answering, also puts the last 200 lines (64 KiB) of the
  app's stderr, stdout and JS console in the flow's output (CI job logs) and `report.json`, and the run folder's
  `agent-calls.jsonl` keeps that output; a device started with `--secret-env` or `--secret-arg` gets no lines there. Ubuntu's apport
  `.crash` reports (`/var/crash`, readable by the member and root) record a crashing process's command line, some of its
  environment and its memory, whatever the core limit; apport skips processes in another mount namespace, which is where
  Frostline runs devices and their apps. A host
  daemon that must list every account's processes and lacks `CAP_SYS_PTRACE` needs `SupplementaryGroups=frostline-proc` in a
  drop-in; logind and polkit need none (measured: a member's ssh login gets its logind session, and polkit checks its processes).
- **Resource usage**: no other account reads an account's resource usage from its cgroups or from systemd. The namespace service
  makes `user-UID.slice` root:<the account's primary group> 0750 and `user@UID.service` 0700 when the account's core starts. systemd
  reads cgroups as root and answers every account on the system bus, so the installer also turns accounting off for every user
  slice, user manager and login session (systemd reports their memory, CPU, task, IO and IP counters as `[not set]` or `[no data]`,
  to root too; limits and the controllers delegated to a user manager stay), and lets only root ask systemd for a unit's process
  list (`GetUnitProcesses`, `GetProcesses`: unit names, pids, command lines). For every account but root, `systemctl status` and
  `loginctl user-status` now print any unit (its own manager and the box's services too) without its process tree. Still readable:
  the box-wide totals of `user.slice` (with few members active, a member can subtract its own share and estimate another's,
  including when their devices start); which accounts are logged in or lingering, and their login sessions as logind describes them
  (`loginctl list-sessions`, `loginctl show-session`: state, leader pid, service, TTY, remote user and host; whether
  `user@UID.service` runs); on a personal box, each process's CPU time and cgroup in `/proc` (a team box hides other members'
  `/proc` entries); which pids exist and each one's account and cgroup, from the kernel's pidfd information or systemd's and
  logind's by-pid calls (on a team box too); and, until the account's next core start, a slice or manager systemd made afresh (after
  the account's last process ended, or a restart of its user manager). Accounts that share a primary group, or are supplementary
  members of another's, read each other's slice: give each member a group of its own (`adduser` does). Monitoring tools read user
  slices' counters from the cgroup files, as root.
- **A device's mDNS listener**: Each device's `mdnsd` listens on UDP 5353 and two other ports on all interfaces. It answers
  no query from another account (measured), but it is a listener on the box's network that nothing needs.
- **Loopback services**: All accounts share the box's loopback, so a service a member starts on `127.0.0.1`, such as a
  Metro packager or a development server, accepts connections from every other account on the box: they can fetch that member's
  JavaScript bundle or call its dev server. Frostline's own front for Metro admits only the member's own processes, but the packager behind it still listens on `127.0.0.1` with no such check, so the bundle stays readable there. Socket names in `/proc/net/unix` and files a member leaves in the shared `/tmp` are
  visible the same way.

**Recommended setup:** give a team box only to people who may see each other's work, the way they would share a build machine. Keep
secrets out of command lines and out of loopback services; a member who runs a packager or dev server on the box should treat it as
readable by every member, or run it on their laptop and give the device its port with `frostline net forward PORT` from the
laptop. People who must not see each other's activity need separate VMs.

## Known Limits

These are known and accepted. Each one is a place where Frostline does not hold a boundary you might expect.

- **Devices use the box's network.** A device has no network namespace of its own. A server an app starts listens on the box's
  network, and an app can connect to any loopback service on the box, including services of other accounts. **That is open by
  default**, because it is what Apple's Simulator does: there `localhost` is the developer's machine, and an app under
  development expects its backend at `localhost:3000`. An app you build yourself is as trusted as any other program of your
  account. **To shut it:** `frostline up APP --own-localhost` gives one launch a `localhost` of its
  own, and `mkdir -p ~/.config/frostline && touch ~/.config/frostline/own-localhost` does so for every launch of your account.
  The launches that Frostline makes of the app by itself, to prepare the next start, follow your last one. `frostline app add`
  starts the app once, so it takes the same word.
  Then the app reaches no service of the box, at loopback or at the box's other addresses, except the ports you forward to it.
  It still reaches the internet, other machines that the box reaches, and a container at the container's own address. It needs
  nftables and a firewall that keeps track of loopback connections. Each such launch is tried first, and refused with the reason
  when the wall would not hold, never started open. Whoever starts a device for somebody else's app should
  always ask for it. Keep the box's firewall closed to what you do not mean to expose.
  **One thing is refused to every device** (this needs nftables too): the addresses where a cloud answers any program of the
  box as the box itself, such as `169.254.169.254`. The app's connection is refused at once. A device that is up while an
  update brings this rule is refused them within 30 seconds, and a connection it has open there ends. One that release 0.2.0
  started keeps them until its next start.
- **No boundary between processes of one account.** The namespace service starts a device's processes for any process of the
  calling account. A sandbox that runs as your account and can reach `/run/frostline-nsd/nsd.sock` does not confine what it asks
  Frostline to start. Do not rely on such a sandbox to hold back code that runs as you.
- **A box without a team is for one person.** On a box installed without `--team`, every local account can use the namespace
  service for its own account. Two accounts can also be given the same device address for forwards, and the first lease wins. If
  more than one person uses the box, install it with `--team`, or give each person their own VM.
- **Devices of one account are not separated from each other.** A device's processes may ask the namespace service for the
  mounts a launch uses, inside the account's namespace. That can affect the account's other devices, never another account's.
- **An app shares its device's shader cache with later Metal apps.** With the Indium Metal layer on (`indiummetal`), an app may
  write the device's shader cache (`.frostline-indium` in the device's own folder), and later Metal apps on that device load it,
  including Mesa's compiled pipeline code. A hostile app can so run its own code in a later app on the same device. Daemons
  that draw with Metal (iconservicesagent) use their own cache, which apps cannot write.
- **Some steps run as root on content from outside.** The shared store build decompresses Apple's runtime as root, after the
  pinned size and measurement checks and the per-segment integrity checks, and before the whole-archive hash. 7-Zip and zstd run
  as root when the installer unpacks a download or an export. A few setup downloads have no size limit before their hash is
  checked.
- **Smaller items inside the account's own namespace.** The namespace service looks up the account's groups as root inside the
  account's namespace. Masking mounts follow links the account itself made. The list of folders never given to a device is
  checked one level deep. The runtime extractor's write limit can be exceeded. All of these affect only the account that
  causes them.
- **Kernel settings.** The installer raises `fs.inotify.max_user_watches`, `fs.inotify.max_user_instances`, `vm.max_map_count`
  and `kernel.pid_max`. That raises how much kernel memory each local user can hold. The account's view of the shared runtime
  store turns file leases off for the whole box (`fs.leases-enable = 0`); a program that relies on leases loses them (item 3 above).

## Out of Scope

- Denial of service caused by an app consuming host CPU, memory, or disk up to configured limits.
- Security bugs inside third-party apps you choose to run.
- Host packages or services you install independently of Frostline.

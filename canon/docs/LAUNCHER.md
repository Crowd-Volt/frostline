# The namespace service, the account's namespace and the shared store

How a device runs for an ordinary account that has no sudo rules, and what the host has to allow.
Code: `stack/tools/frostline_nsd.py` (the service, root), `frostline_launch.py` (the account's client),
`frostline_nsproto.py` (the wire format), `frostline_store.py` (the store), `runtime/ui-runtime-inputs/store_trust.py` (the one trust rule).

## What it is

**One root service, started by systemd on the first connection** (`frostline-nsd.socket` listens on `/run/frostline-nsd/nsd.sock`, mode
0666; `frostline-nsd.service` is `python3 -IB <kit>/stack/tools/frostline_nsd.py serve`). A second socket, `frostline-nsd-root.socket` on
`/run/frostline-nsd/root.sock` (mode 0600, root only), carries the operations that change the team (`team.add`, `team.remove`, `team.set`, `team.enroll`,
`team.sync`): the shared socket refuses them whoever asks. Every account connects to the shared socket; the service learns who it
is from the kernel (`SO_PEERCRED`, `SO_PEERPIDFD`, `/proc` of that pidfd's process), never from the message. It does a fixed list of
operations. Nothing a client sends is a path to mount or a program to run (a `tree` is told a worker script for the fixed interpreter, its arguments and its
environment; the program the service executes is its own, from the table below):

- the namespace is built from the kit the service runs from, the store pointer root wrote (`/etc/frostline/store`), the account's own
  views in the store, and the account's own state folder (a folder it owns with mode 700; made with the account's own file rights);
- the programs are a fixed table of the kit's own: `libexec/frostline-core`, `python3 -B <kit>/stack/tools/frostline_tree.py host`,
  `python3 -B -E <kit>/stack/tools/frostline_tree.py tree`, and `python3` plus a file under `<kit>/stack/tools` (`enter`).

There is **no AppArmor profile, no user namespace and no `kernel.apparmor_restrict_unprivileged_userns` change** anywhere. (Round 1 had a
label on a launcher script any account could run: `LD_PRELOAD` or `ptrace` of it gave any account a capable user namespace. That file is
now a client with no privilege at all; `userns-setup.sh` removes the profile and the sysctl fallback when it finds them.) Ubuntu's restriction
applies to root too (a root-made user namespace has no capabilities there), which is why the service makes only a **mount** namespace: no
user namespace exists, so there is nothing to restrict and nothing for a device to turn into one.

## The account's namespace

One mount namespace per account, made by the service (a child that becomes the account and keeps `CAP_SYS_ADMIN` only until the last mount is
made), kept alive by an idle `sleep` that lives in it (`frostline-ns-holder`; the kernel does not let a mount namespace file be bound from a
namespace of a newer age, so a file cannot hold it). Inside it the box looks like the installed layout every Python and Go path already
assumes:

| Path inside | What it is |
|---|---|
| `/var/lib/frostline` | the account's real state folder (`~/.local/state/frostline`), bound there. Cache keys and seals contain this path, so it is the same for every account and the shared store can be used by all |
| `<kit>` | the kit, a read-only bind of itself |
| `/var/lib/frostline/{cache/runtimes,derived,machine.json}` | the shared store's folders, read-only, from the account's idmapped view of the store |
| `/var/lib/frostline/{protected/views/KEY,protected/dyld/KEY}` | the views and dyld caches this account built and the administrator published: read-only, from the account's own idmapped view `<store>.d/<uid>.own` of `<store>.a/<uid>`, which no other account's namespace mounts |
| `/etc/frostline/*` | a read-only tmpfs of root's files: `state`, `home`, `user`, `wrapper`, `userns.json` (the record of what is trusted and where the real state is), and the administrator's `run`, `frame-step`, `ksm` when root-owned. Nothing that runs in the namespace has a capability, so nothing can make it writable |

The root-owned files of the kit and the store show as uid 0 inside (there is no user namespace), so `store_trust` keeps both rules: root's, or on a
mount the service recorded as trusted.

## The operations and who may ask

| Operation | What it does | Who |
|---|---|---|
| `hello` | the caller as the service sees it, the kit it serves, whether the account's namespace is up | anyone |
| `ns.up {state?}` | make (or find) the account's namespace; idempotent. Its state folder is the account's own (`~/.local/state/frostline` by its passwd entry): a request, here or on a `spawn`, that names another folder (another `HOME` or `FROSTLINE_STATE`) is refused before anything is touched. A namespace of another kit, or of a changed team, is replaced, and ends only after the new one stands | an account, not a device process |
| `ns.down {uid?}` | forget the namespace (processes inside keep it until they exit); root names a uid (the installer, at a kit switch) | an account, root |
| `ns.refresh {uid?}` | mount into the live namespace what was published for the account since it was built (a view, a dyld cache), so its running core sees it; `up` does the same when it finds the namespace for this kit. `frostline_store.py publish` and `attach` ask for it. It replaces and detaches nothing | an account, root |
| `store.prune {dry_run?, active_only?, uid?}` | the account's published shared caches that no installed kit admitted and no running device leases or maps (`frostline_store.py prune`): listed, and removed only with `dry_run: false`. `frostline gc` asks it | an account, root (names the uid) |
| `facts {pid, ino, view?}` | the cgroup, `NoNewPrivs` (any thread) and all four uids and gids of the asker's own task (a process or a thread), named by its pidfs inode, read as root: the core's admission asks it for a caller `hidepid=invisible` hides from the core (a non-dumpable core step or supervisor). With `view` it adds what the core's check of device threads reads of a hidden thread: its process id, state letter, process start time and mount table (at most 48 KiB). Any process that is not the asker's, or ended, is one refusal. The connection stays open: the core keeps one, and each further request on it is read afresh (no answer is kept) after the asker is classified again; another operation, an asker that is no longer an account process, 300 s idle, or a service stopped or restarted since (its workers outlive it: `KillMode=process`) ends it, and the core dials again (once per question; then it refuses the caller) | an account, not a device process |
| `facts {tasks, over}` | the same connection's question about up to 64 of the asker's own threads at once (`tasks`: pairs of thread id and pidfs inode), for the core's check of device threads. Each has its answer, in the order asked: ended or not the asker's (one answer for both), or its process id, state letter, process start time, cgroup and the number of its mount table. A device's table has rows for every device of the account that is up, and the check judges by the rows over its private folder alone, so of each table the answer has only the rows whose mount point is one of the folders in `over` (one or two) or lies above one, and a row that could be read in more than one way; `over` in the answer marks that. Threads of one mount namespace and root share a table within one request, and no answer is kept for the next. A table is read whole and from one moment (again when a mount came or went meanwhile). One longer than 8 MiB, one that does not stand still, a thread that cannot be read, or an answer past 64 KiB refuses the request; the core then asks about fewer threads, and refuses when one alone does not fit. With more threads than one request takes, the core has up to three further connections open until the check ends. A service that does not know the question refuses it, and the core asks it about each thread with `view` | an account, not a device process |
| `localhost.asked {unit}` | whether the device of this launch unit has a localhost of its own, and the ports of the machine that it was refused although a program listens there, once each, without the ones a forward has opened since. `frostline logs` asks it | an account, about its own devices |
| `ns.selftest` | make a throwaway namespace, mount in it, drop to the account, check no capability is left (the installer's check) | an account |
| `mount {argv}` | one of `mount --bind -o ro VIEW TARGET`, `tmpfs PREFIX BYTES`, `umount PATH`, made inside the account's namespace by `frostline_mount.mount_verb` (the root helper's checks: paths below the state, a launch's own folders, the account as owner, no link components), run by a child that has become the account (no supplementary group) with `CAP_SYS_ADMIN` only, so every path is opened with the account's own file rights, never as root | an account or a device unit's process |
| `spawn {kind, argv, env, nfds}` | start a process in the account's namespace, as the account; the connection is its handle (below) | see the kinds |

**Peer classes.** `root` (uid 0), `device` (a process of a launch unit: a cgroup with a component `ios-linux-app-*`, or any thread with
`no_new_privs`) and `account` (everything else). A device process may ask for `mount` and `tree`, and, **when it is the only process of its
unit's cgroup** (the unit's first process, or its `ExecStopPost`), `supervise` and `enter`; nothing else. A hostile app inside a running
unit is never alone in it (the supervisor outside its domain is there too), and a tree's mount namespace does not show the socket
(`/run/frostline-nsd` is covered). Processes that run no more code do not count: `cgroup.procs` lists a killed process until it is
reaped, so after a memory kill of the unit systemd starts `ExecStopPost` while dozens are still listed. Zombies, processes already gone,
and ones exiting or with SIGKILL pending are left out, thread by thread (a group leader whose own thread ended reads `Z` while its
other threads run). Both the unit's process list and each process's thread list are read again after the judgement, and anything new there means something still runs (an ended process never runs again); a thread list that changes under its read can skip a thread, so the kernel's own thread count must agree with it, or the process is judged again, at most three times, and then counts as live. A process `/proc` no longer shows is gone only when the kernel says so (a pidfd). A refusal of a launch unit's process is one journal line naming the live processes, since systemd runs the stop hook with `-`.

**The kinds of `spawn`**, each a child of the service's worker that joins the account's mount namespace as root, moves itself into the caller's
cgroup (below `/user.slice`, the caller's own: the unit that asked owns it, its limits, its `cgroup.kill`, its journal; the caller's rlimits,
umask and `oom_score_adj` are copied), then becomes the account:

| Kind | Program | Account's groups | Capabilities | `no_new_privs` | What else |
|---|---|---|---|---|---|
| `core` | `<kit>/libexec/frostline-core ARGS` | kept | none | no (the core refuses callers that have it) | the socket-activation descriptors (fd 3...), `LISTEN_PID` and `WATCHDOG_PID` renamed for the new pid; `FROSTLINE_HOME`/`FROSTLINE_STATE` set. Before it starts, the account's `user-UID.slice` is made root:<its group> 0750 and its `user@UID.service` 0700 (#2124: no other account reads its counters or unit names from the cgroup files; `userns-setup.sh` closes the same over the system bus); the core does not start if that fails |
| `enter` | `python3 [-B -I -S] <kit tool> ARGS` | kept | none | no | the Python verbs the core does not serve; a unit's `ExecStopPost` |
| `supervise` | `python3 -B <kit>/stack/tools/frostline_tree.py host ARGS` | **none** | none | yes | its own mount namespace: the core's private staging masked at both paths of the state, the home folder hidden |
| `tree` | `python3 -B -E <kit>/stack/tools/frostline_tree.py tree python3 -B -I WORKER.py ARGS` (the supervisor's child): the program is the service's; the client sends only the worker script (an absolute `.py` path), its arguments and a typed environment (`tree_env`: names and strings; the service refuses `LD_*` and `FROSTLINE_NSGUARD*` names and does not filter `SUDO_*`) | **none** | none | yes | its own mount, IPC and devpts namespaces, the session hidden, Landlock (needs ABI 6, Linux 6.12), the cgroup files read-only, private `/tmp`, `/var/tmp`, `/dev/shm` |

Every environment variable the caller sends is passed on except `LD_*` and `PYTHON*`; a `tree` gets `PATH`, `LANG`, the environment it asked for (`tree_env`, checked as above) and its own markers.
Descriptors 0, 1, 2 and the `nfds` more are the caller's own, passed over the socket; nothing else is inherited. The client
(`frostline_launch.py`) stays as the unit's main process: it relays signals and exit status, and for the core it relays the unit's
notifications (the core is given a socket of the client as `NOTIFY_SOCKET`; a `Type=notify` unit listens for its main process). It is
non-dumpable, which closes its memory, descriptors, namespace links and root to the account's other processes but not its mount
table: while `/proc` has no `hidepid`, the kernel shows `/proc/PID/mountinfo` whatever the dumpability (measured, Linux 6.17 and 7.0). The core's check of device
processes passes the client only because the service vouches for it (`/run/frostline-nsd/standin`), and refuses a device thread whose
mount table it cannot read. A `/proc` mounted with `hidepid` would show a non-dumpable device thread to its own account as gone, and
the check passes over a thread that is gone, so the check refuses at once while its `/proc` has `hidepid=ptraceable`, or
`hidepid=noaccess` with a `gid=` group the core is not in (measured, Linux 6.17: a non-dumpable same-account process is
absent, a dumpable one shown, and the group shows both). Under `hidepid=invisible` without the group (#2134: the core is in no
procfs group) a thread `/proc` shows as gone is pinned by a thread pidfd: one that lives is hidden, and the core reads it through
the service's `facts` with `tasks` (its process, state, process start and the mount table's rows over the private folder, as root, for the core's own account only),
then holds it to the same rules; without the service it refuses.

**Capabilities in the service's workers.** A child that must still make mounts (a supervisor's or a tree's namespace, the namespace
builder) first becomes the account's user and group with `CAP_SYS_ADMIN` and `CAP_SETPCAP` kept, so every path it opens is opened with the
account's own file rights (a path the account cannot reach is not mounted for it), then clears every capability set, the bounding set too,
sets `no_new_privs`, and execs. The account's code never runs with a capability.

## For the arbiter (P3): how to extend the service

The operation table is `frostline_nsd.OPS` (name, who may ask, whether descriptors are allowed); the wire format is `frostline_nsproto.py`
(length-prefixed JSON, descriptors on the first message). A new operation is one handler and one row. Device slots are a lease on a
connection: `slot.acquire` replies when a slot is free and holds it until the connection closes (the same pidfd rule frees a slot whose
holder died); `slot.list` is a root operation. The service already keeps no state in its accept loop that a worker needs: a worker is a
forked child per connection, so slots live in the accept loop (an inline operation) or a state file under `/run/frostline-nsd`.
Per-uid limits (`workers_per_uid`: two requests for each device that the machine's memory carries or the administrator opened, never more
than a quarter of `MAX_WORKERS`) are the first quota. The forward lease (`frostline_forward_lease.py`) moves here the same way.

## The shared store

Root builds it once, in place; accounts read it, nobody writes it through their view.

- `frostline_store.py build` runs `frostline setup` as root in a mount namespace where `/var/lib/frostline` is the store, with umask
  002 (what the builders were written for): the runtime and its seal, the derived trees, `machine.json`.
- Each account's first launches build the views and the dyld caches in its own state folder (they depend on its apps and
  variants); `frostline_store.py publish --account NAME` moves them into **that account's own published folder** `<store>.a/<uid>`
  (a rename: the inodes stay, a copy would break their seals). Nothing built by one account is ever mounted into another's
  namespace: a view or a cache is code the devices of its account run, so it is only ever the account's own code.
- `publish` is an administrator's action (the installer runs it) on a tree the account, and device code running as it, could write a moment
  before. Each key is renamed into a folder only root can enter, made root's there (owner first, then extended attributes and ACLs, then
  the mode, checked on the descriptor) by an iterative walk through descriptors opened without following links, and given its name
  only after that succeeded (a view's identity is made again while it is still in the staging folder). It refuses a device, a socket or a pipe, a mount inside the key, a tree deeper than
  200 folders or with more than 3 million entries, and removes what it moved; it needs `fs.protected_hardlinks=1` and takes a lock so two
  publishes do not meet. It records each view's tree identity again (making the files root's changes their ctime, and the integrity check
  20 s into a launch compares it), reading `record.json` through the view's descriptor without following a link. A descriptor the account
  still holds open on a file keeps its write access to that file; the exposure is the account's own published layers, nobody else's.
- A file with several names is normal in the dyld caches (`dyld_cache.carry` makes a new kit's generation out of hard links to the old
  one's files; a new view may share links the same way). All keys are made root's before any gets its name, such a file or link is taken
  only when every one of its names was found in a folder already closed, and folders get their modes only after that. A key that has a name of a file elsewhere stays, and so does every key sharing a file with it (`kept`).
- Publish moves only keys nothing uses, from kernel state: a mount in the account's namespace (a stable simulator root, a device's
  launch) or a generation's lock (a running device's lease) leaves the key in the account's state (`kept`, not a failure; a later install
  takes it). It holds the dyld folder's own lock meanwhile, so no cache is carried, published or removed under it. The installer first
  ends its own users, in order: the background pass (by pid), that pass's warm-up session (`down`), the unused stable roots; it publishes
  once and starts the pass again. A person's running device is never ended. A rollback to a kit whose `publish` predates linked keys
  publishes nothing: what stays in the account's state works as it is.
- `frostline_store.py attach --account NAME` makes `<store>.a/<uid>` (root's, 0700, tied to the account's name: a uid that a new account reuses after the old one was removed gets a fresh folder, the old one is moved aside) and `<store>.d/<uid>` (the store) and `<store>.d/<uid>.own` (its published folder), read-only **idmapped** binds (root → the
  account's ids). Inside it every file shows as the account's own with the mode it was built with, which is what the runtime's checks
  of its layers (owned by the user, receipts 0600, views 0700) were written for: they hold unchanged. The service refuses a view that mountinfo does not show as read-only, idmapped and a bind of the right source.
  Because the account owns every file it sees there, it can open any of them, root's 0600 files included, and so lock it or (as
  the owner) lease it. So `attach` turns file leases off box-wide (`fs.leases-enable = 0`) before it mounts a view and refuses
  to mount one when it cannot (`check` names leases that are on, and every lease or NFS delegation still held on the store's file
  system from before, from `/proc/locks`; `attach` says those too), and no lock root waits on is in the store or in an account's
  published folder: the store build's setup lock is `<store>.locks/setup.lock` (root's, 0700), publish and prune lock
  `<store>.a/.lock`, and the build runs no views gc on the store (its lock is on the store's `protected/dyld`, a folder every
  account can open). `publish` tries the account's own `protected/dyld` lock once, without waiting, before it takes
  `<store>.a/.lock` (as prune does), so no account's lock holds up another's publish or prune. Root-only store files are
  readable through every view; that is accepted, and `check` bounds it: it fails on any store file other accounts cannot read,
  outside the kit's two pinned 0600 receipts (`derived/coreglyphs/receipt.json`, `derived/extra-fonts/receipt.json`).
- **One owner** (`frostline_store_mode.py`): a disk that takes no idmapped mount, as in an unprivileged container. `frostline_store.py
  prepare`, which the installer runs before the build, tries one on an empty folder. Where it works, all of the above holds and nothing
  is different. Where it is refused, a first install for the machine's only account goes on as one-owner; an installed machine changes only
  with `--one-account`, and one whose store phones have used, or whose store is a mount of its own, not in place. Root writes
  `/etc/frostline/store-owner` (`{"uid", "gid"}`; a record that cannot be trusted stops everything).
  - `/var/lib/frostline-store` is then a folder that only root can enter (0700), with `store`, `store.a` and `store.locks` in it, and
    `/etc/frostline/store` names the `store` in it. The views stay at `/var/lib/frostline-store.d/<uid>` and `<uid>.own`.
  - What the account sees (`cache/runtimes`, `derived`, `machine.json`, its published layers) is the account's on the disk. Root builds as
    before and hands it over after (`hand_over_store`): the owner is in no seal, and what is handed over already is not touched, as that
    would move its ctime. Downloads, tools and locks stay root's.
  - The views are plain binds, read-only before they are attached (`mount(8)` closes a bind only after it has attached it).
  - The service asks for the closed folder, the read-only bind of the right source and the recorded account. It does not ask for the word
    `idmapped`: mountinfo has it on every mount of a disk that the host idmapped.
  - Published files are the account's again, so a descriptor kept on one would write to it. `publish` leaves a key that a process has open
    or mapped (`kept`), looks once more when the key is shut, and removes a key that was opened in between. A descriptor on its way through a socket is
    not seen: that reaches the account's own published layers, never the runtime.
  - `frostline team add`, `team box` and another account's install are refused.
- The kit and `/etc/frostline` are root's files: they show as uid 0 inside the namespace (there is no user namespace), and the service checks
  before it builds that the path and every parent are root's and closed to others, mounts them read-only, and lists them in
  `/etc/frostline/userns.json`. `store_trust` accepts a file that is root's or lies on a mount that record lists (the store's folders show
  as the account's own because of the idmap, so the listed mounts are how they are told from the account's writable ones).

## Resource views and the shared store

A device runs from a **resource view** its account builds: a tree of links into the composed runtime (`derived/runtime`) and the
runtime layer (`cache/runtimes`). Both are the store's, on another mount than the view and not the account's files, so **no hard
link from a view to them exists** (`EXDEV`; `fs.protected_hardlinks` would answer `EPERM` on one mount). Building views on the
store's mount is not an option: it would give an account a writable name for root's inodes.

So the composed runtime's images are themselves relative links into the layer (`frostline_derive.py` decides what
stays a real file). A view's link to an image ends in the layer's bundle, which is Apple's complete one: the image's real path has
its `Assets.car`, `.strings`, plists and models beside it. There is **one inode per image for every view**, which is what the dyld
shared cache validates (inode and mtime). Two things must not be used to give a bundle its resources:

- a **copy** of the image into the view (a second identity: a cached image's copy is a root override loaded beside the cache's);
- an **absolute `/Volumes/SystemRoot` link** to the image (the shared-cache builder does not see it as a file of the view).

derive hashes each layer file against the kit's pin before it links it; later changes to the layer are the layer verifier's
(`base_layer.verify`), as for every other file of the layer. One copy remains: P193's, of an image derive keeps as a real file whose
folder has layer-only siblings (`usr/lib/usd/libusd_ms.dylib`, `IOKit`, `libGPUCompilerUtils.dylib`).

## What a device can and cannot reach (and the residuals)

A device tree runs as the account's uid, in the host's user namespace, with **no capability and an empty bounding set**, `no_new_privs`, **no
supplementary group** (round 1 could not drop them inside a one-uid user namespace), Landlock (filesystem, signals and abstract sockets
scoped; mounting is refused to a Landlocked process), the home folder and the state's private folders hidden, `/run` and `/dev` a **short list of
their entries** (below), the folders of `lxd` and `incus` under `/var` hidden, private `/tmp`, `/var/tmp`,
`/dev/shm`, its own IPC namespace and pty instance and POSIX queue mount, and a **system-call filter** (`frostline_seccomp.py`, installed by the
namespace service as the last step before it execs the tree, so it holds for every process of the device): the calls measured on the app
board plus Darling's own are allowed; mounts, namespaces (unshare, setns, clone with a `CLONE_NEW*` flag), BPF, perf events, keyrings, ptrace
and `pidfd_getfd`, module and kexec loading, io_uring, userfaultfd, handle-based opens, the kernel log, the clock and the host name answer
EPERM; `socket` takes unix, inet, inet6 and netlink only (not inet as `SOCK_PACKET`, which the kernel makes an `AF_PACKET`
socket) and `socketpair` unix only: another family answers EAFNOSUPPORT before the kernel loads or runs its code (netlink takes the
routing protocol only; inet's protocol is not checked, so it may still load a protocol's module, such as SCTP); the calls that set a
process's limits, processors and priorities take the caller itself only (process number 0); `clone3` and every call outside
the policy answer ENOSYS; a call of another architecture ends the process. `process_vm_readv`/`writev` stay allowed (darlingserver
reads its clients' memory): the kernel's ptrace check, Landlock's ptrace scope and Yama still decide whom they reach.

**`/run` and `/dev` are shown by a list, not hidden by one** (`frostline_nsd.py` `show_tree_places`). A daemon's socket answers every process that
may open it, and a list of what is hidden misses the ones nobody thought of. Each place is covered with an empty read-only folder that holds:

| Shown | Why a device needs it |
|---|---|
| the file `/etc/resolv.conf` leads to, when that is in `/run`: a copy, `/run/frostline-resolver/resolv.conf`, which the service keeps new | the device's DNS daemon and its network state read the machine's DNS servers |
| an empty `/run/user/UID` | a kit tool in the tree tells by it that it is in one |
| `/dev/null`, `zero`, `random`, `urandom` | the runner links them into the device's own `/dev`; apps open them by name |
| `/dev/fd`, `stdin`, `stdout`, `stderr` | links to a process's own descriptors |
| `/dev/pts`, `ptmx`, `shm`, `mqueue` | the tree's own, mounted fresh |

A socket, a node or a mount made later is under the cover and never seen, so a daemon that starts again after the device did makes none it can
reach. One more entry needs its reason in the table there and a line in `tests/test_nsd.py` (`TreePlaces`). Four things to know:

- **DNS servers that change while a device runs reach it within 45 seconds**, as when a laptop joins another network or a VPN. The machine puts a new file
  in place of the old one, so the service copies it (at each device's start and on every tick, 30 s), the device's network state reads the copy every
  5 s, and its DNS daemon is told within 10 s (`dnssd.go` `followResolver`). The daemon then asks the new servers and no other, and forgets the answers of the
  ones that are gone (`arm-dnssd/patches/0006`, `0007`). A device of a dev overlay has no such holder: start it again.
- **A resolver file that leads nowhere** is said in the service's journal (`journalctl -u frostline-nsd`), with where it led. The device starts and has no DNS
  servers, so it finds no name on the internet.
- **Nothing in a tree can be asked who an account is** when the answer comes over a socket in `/run` (systemd-homed, LDAP, Active Directory). The
  service puts `HOME`, `USER` and `LOGNAME` into the tree's environment (`tree_env`), and what runs there uses those.
- **A device that was up before an update** keeps the view it started with until it starts again.

### A walled device (`up --own-localhost`)

The device of a launch that asks for a localhost of its own gets more than the rules in
`frostline_forward_lease.LocalWall`: the service hands its tree a root folder, a machine name, a cgroup folder and process numbers of its own
(`frostline_nsd.py` `Walls`, `fork_apart`). Any other device starts as it always did. The first word about a launch unit stands for its life, so a second tree
of a walled device is walled too (`LocalWall.walled`), and a wall that cannot be made is a device that does not start.

| It sees | What that is |
|---|---|
| `/usr`, and `/bin`, `/lib`, `/sbin` as links into it | the machine's, read-only (`WALLED_PLACES` has the reason for each entry) |
| `/etc` with eight names | `alternatives`, `ld.so.cache`, `localtime`, `ssl/openssl.cnf` are the machine's; `hosts` and `nsswitch.conf` are the service's own text (`WALLED_FILES`); `resolv.conf` leads to the copy in `/run`; `frostline` is what every device sees |
| the kit, the state folder, `/run`, `/dev`, `/proc`, `/tmp`, `/var/tmp`, the home folder's cover | as every device sees them |
| `/sys/devices/system/cpu`, `/sys/kernel/mm/transparent_hugepage` | read by programs at their start |
| `/sys/fs/cgroup` with one unit in it | its own, at its own path. It has no cgroup namespace: the runner finds its unit by that path |
| the machine's name `iphone` | |

Everything else of the machine is not there: `/home`, `/var/log`, `/srv`, the rest of `/etc` and `/sys`, the machine's services, the processes of
other devices. So its status bar shows a full battery and full Wi-Fi on a laptop too. One more entry needs its reason in the table and a line in
`tests/test_nsd.py` (`WalledRoot`).

The root folder is an empty one of root's on the machine's disk, `/var/lib/frostline-store.roots/<sum of its entries>`, made at the first start that
needs it and then used by each. It is not a tmpfs because an app came up 0.2 s later in one (MEASURED). **Never remove or change one while a device
runs**: a name taken out of it takes away what the device has mounted there. A new kit makes a new one, as the kit's path is among its entries;
one is some forty empty folders and files. Only root can list them, and what a start that was ended half way had begun goes with the next start that
makes one (`sweep_half_made`).

**Before you go back to an older kit:** one that does not know the word refuses `up --own-localhost`, but it does not read the account's file
`own-localhost` either, so there each device starts as an ordinary one and nothing says so. Stop using the file before you go back.

**Its process numbers are its own.** The tree is process 1 and counts from there (`frostline_nsd.fork_apart`, a PID namespace), so no process of the
machine and of no other device has a number inside. The launch's supervisor stays outside it. What that means for the code around it:

- A number that the device writes down (`frames/client-pid.txt`, `frostline-hosted-N.ready`, `runner.pid`, the exit receipts) is **its own**. The
  session record, the log and `status` keep that number: a restarted app has another one, as on any device, but it is no process's out here.
  `status` has the machine's beside it, `app_pid_on_this_machine`, for whoever looks with `ps`, `top` or a debugger out here.
- **Whoever opens `/proc`, takes a pidfd or sends a signal asks first which process is meant**: `frostline_runs.process_of(session, number)`,
  `processOf` in `hostfacts` (Go) and in the parked supervisor (its record says `own_numbers`). They look for the process of the launch unit whose
  last number in the kernel's `NSpid` line is that one. A new reader of a device's number does the same, or it reads another program's process.
- The tree has the duties of a first process (`frostline_tree.first_process`): it takes in every process that loses its parent, and a signal
  to end it ends its worker first. The kernel drops a signal to it that it does not handle. When it ends, all of the device's processes end.
- Inside, `cgroup.procs` of the unit lists the supervisor's processes as `0`; `run.py` `relaunch_unit_members` leaves them out.
- A device that was up over an update and was walled by a kit from before this one keeps the machine's numbers; `process_of` finds those too.

What it still shares with the account:

- **The network.** The device shares the host network namespace, so it reaches the internet, the networks around the machine and the machine's own
  services as the account does, and two devices cannot both listen on one port. **Decision: `localhost` is the machine unless a launch asks
  otherwise**, because in Apple's Simulator it is the developer's machine and apps under development count on it.
  **A localhost of its own** is for an app that nobody here vouches for: `up --own-localhost` for one launch, the file
  `~/.config/frostline/own-localhost` for every launch of the account (`own_localhost` in `frostline_config.py` decides, in one place;
  `OWN_LOCALHOST` there is the default). What listens on the machine is then refused to the device: on `127.0.0.1`, on `::1` and at the machine's
  other addresses, TCP and UDP, also a port that a container publishes. The namespace service holds an nftables table of its own for this,
  `inet frostline_local` (`LocalWall` in `frostline_forward_lease.py`). It gives each such launch unit a number, marks the unit's calls
  to the machine with it, and at the receiving end lets through the ones below. Every call and every datagram is judged, also one that the kernel
  counts to an earlier connection: a device's call to itself leaves a record, and a server of the machine may start at that port later.
  - the device's own servers (an app and its test runner, a server inside the app);
  - the forwards' own listeners at `127.100.0.0` to `127.199.255.255`, known by their socket mark, and so also the device's own `localhost:PORT`,
    where each forward of such a device is as well;
  - port 53, because the machine's resolver is often at `127.0.0.53`.

  Everything else is refused at once, never left hanging, also an address that the machine translates to itself (a cluster's service address, a
  proxy that takes every connection). A datagram to everybody (broadcast, multicast) goes out to the network and to no program here, the
  device's own included; only Bonjour's names pass. The account's other programs still reach the machine, and they still reach a device's
  servers. The table is made sure of before a device's first code runs and every 30 seconds. **A start that asks for it tries it first** (`LocalWall.prove`): a
  process of the service in the device's cgroup must fail to reach a server that the service opens, and must reach one of its own. When the wall
  cannot be had (no nftables, the kernel refuses the rules, the machine's firewall keeps no record of loopback connections or writes over their
  marks), the launch is refused with the reason and the app does not start. A device that is up when such a `notrack` rule comes loses its own
  servers too, and gains nothing. The first word about a device stands for its life: it cannot open its own
  wall by asking the service for another tree, and a device that began without one gets none. Where no launch asks, there is no table and a tick
  does nothing for it.
  - **Whoever starts a device for somebody else's app** (a hosted device, a preview of a fork's pull request, an editor that runs a stranger's
    project) asks with that one word, `--own-localhost`, or sets the file for the account that does nothing else. The session
    record says it (`ownlocalhost` in `variant`), whoever decided it. What copies a device or takes its place has the same: a fork, a restart
    for a WebGL setting, Safari for a web link (`LocalhostWord` in `domain/lifecycle`), a flow's `launchApp`, also when the device has ended, and
    `up --state`, which takes no paused copy that has another one. The core marks such a launch (`StandsIn`), and it changes nothing about the
    app. A new `up` that somebody types is a new word. `frostline test`, `suite`, `compare` and `agent-device` start devices of their own and
    have no option for it: they follow the account's file.
  - **Frostline starts apps by itself too:** to record the order of their files, for a new shared cache, for the LaunchServices store, and once at
    `app add`. Such a launch gives an app no more than the last launch did that somebody asked for: a wall is noted with the app
    (`localhost_note` in `up_effects.py`, below the state's `protected`), and `app add APP --own-localhost` says it for an app that nobody has
    started yet.
  - **The phone that a `down` leaves ready** (the warm pool) has the localhost of the one that ended, decided before anybody's app runs in it. An
    `up` takes it only when it has what that `up` would give (`_claim_localhost`); else it is ended and a device starts as if there were none.
  - **The person reads it where they look:** the table remembers, once a port, what a device was refused although a program listens there.
    `localhost.asked` gives that list and `frostline logs` says it, with the command that opens the port.
  - **`up --machine-localhost`** is the way out for one launch where the account asks for all. Code mode refuses it to scripts; anybody at a shell
    of the account can pass it, and can take the file away.
  - **`device conditions`** carries an app's connections from beside the device, so its relay refuses such a device everything that ends at this
    machine by the kernel's routes, and `device conditions` lists it. It cannot tell an address that the machine only translates to itself.
  - **The service remembers** what each device was told in `/run/frostline-nsd/local-wall.json`. When the file is lost or damaged, the next tick
    learns it from the kernel's table, and the other way round. When both are lost within one tick (30 seconds), nobody can tell any more, and
    the device is open until its next start.
  - **What stays open:** a container at its own address, other machines on the private network, and a proxy that takes the machine's connections by
    routing (TPROXY) instead of by translation. Shutting those needs a network namespace for each device (a veth pair, NAT, and a new place
    for Metro, the forwards and the DNS relay). And one port at a time: when a program of the machine asked a server in the device by UDP, the device
    can go on answering at that program's port as long as it never pauses, also when another program has the port by then. And while a program
    of the machine shares its UDP port with the device (`SO_REUSEADDR`, in practice Bonjour's 5353) and sends from it to the same server, some of
    the device's datagrams reach that server too.

  **Also refused: the addresses where a cloud answers any process of a machine as that machine** (AWS, Azure, Google, Oracle,
  Alibaba; IPv4 and IPv6; `CLOUD_V4` and `CLOUD_V6` in `frostline_forward_lease.py`). The namespace service holds an nftables table of its own,
  `inet frostline_cloud`, that matches the account's device slice, so the account's other programs still reach them. A connection is reset at
  once. Port 53 stays open, because the DNS server of some clouds has the same address. The service makes sure of the table before each
  device starts and every 30 seconds. It takes the table away when no device is left, and looks once more when it is stopped, so an older kit
  that is installed while no device is up finds nothing of it. **It needs nftables:** without `/usr/sbin/nft`, or when the kernel refuses the rules, devices start and can reach
  the addresses. `frostline doctor` says so, and `journalctl -u frostline-nsd` has the reason at each start. There is no setting to allow
  the cloud's addresses.
- **`/proc`.** Each tree mounts a procfs of its own with `hidepid=invisible`, so a device lists and reads only the processes it may ptrace
  (its own Landlock domain's and the ones nested in it), not another account's, a sibling device's or the host's. The tree shares the host's
  PID namespace; a PID namespace per tree is possible (the service is root), changes every pid the runtime reports across the boundary and
  needs an audit first.
- **Sockets outside `/run` and `/dev`.** `/var` holds what a device needs, so a daemon's folder there is hidden by its name (`HIDDEN_DIRS`), and only
  when it exists as the device starts. A daemon that keeps a socket for everybody elsewhere is reachable. An account in the `docker` group is
  root on the host whatever the device does: keep device accounts out of it.
- **Open descriptors of a published tree**, above.
- **Sockets of two devices of one account.** `frostline_fwdnames.connect_in` refuses a hard link to another device's socket by `st_dev`, which holds
  while each device prefix (`<state>/dn-*/p`) is its own tmpfs: the `tmpfs` mount verb of this service makes exactly that (`storage.prefix_tmpfs: true`
  in every launch measured), and the store's layers (read-only, no sockets) are the only shared file system a prefix sees besides the account's state.
  A launch that falls back to a disk prefix (not enough memory for the tmpfs) shares the state's file system with the account's other devices, and the
  `st_dev` test no longer tells them apart: `connect_in` should then compare the resolved path with the device's own prefix (security note FROM-sec-flake.md).

An upgrade needs the service restarted (the installer does it) and, for a changed store, `frostline_store.py attach` run again once; a launch
before that is refused with the command to run. `publish` and `attach` ask the service to mount the new views into the account's live namespace (`ns.refresh`); nothing is replaced or detached. A kit change leaves the replaced kit's published dyld cache (about 3 GB) behind: `frostline_store.py prune` removes every published cache whose key no kit in `PREFIX-kits` (or `PREFIX`, `PREFIX.prev`) has admitted (`kit-generations.json`) and that no process leases or maps; when no installed kit has admitted any, the newest stays for the next launch to carry forward. It also removes a published view that an account noted as wrong (`protected/views/.aside-KEY.json`), when no launch has it mounted and root's own look finds the same, and a view that stood in for one that is right again. `install.sh` runs it before an update's disk check and again once the retired kits are gone; `frostline gc --yes` asks the service for the account's own (`store.prune`). `publish` itself refuses a key that a stable simulator root or a launch of the account has mounted in its namespace (a mount follows the rename into root's folder and then shows root's 0700 files, so every launch on it would die on EACCES): it names the mount and says to end what uses it first; the installer does that (it releases the account's unused stable roots) before it publishes.

## What the host needs

| Need | How | Reverse |
|---|---|---|
| the namespace service | `userns-setup.sh` writes `frostline-nsd.socket`, `frostline-nsd-root.socket` and `.service` (system units) and enables the sockets | `systemctl disable --now frostline-nsd.socket frostline-nsd-root.socket frostline-nsd.service`, delete the units |
| mount points `/var/lib/frostline`, `/etc/frostline` | made by `userns-setup.sh` (empty, root's; `/var/lib/frostline` 0700, as is a moved box's old state there) | remove |
| privileged ports | none: a forward's listener comes from the namespace service (root binds it above 1023; a DNAT maps the device's port). `userns-setup.sh` removes an older kit's `/etc/sysctl.d/62-frostline-ports.conf` and puts `net.ipv4.ip_unprivileged_port_start` back to 1024. Known gap: an app that binds a port below 1024 itself gets EACCES, where the simulator on a Mac lets it | |
| resource usage stays each account's (#2124) | `userns-setup.sh` writes `90-frostline-private-usage.conf` in `/etc/systemd/system/user-.slice.d`, `user@.service.d` and `session-.scope.d` (accounting off: systemd reports no counter of a user slice, manager or session; limits and delegated controllers stay) and `/etc/dbus-1/system.d/frostline-private-usage.conf` (only root gets a unit's process list) | delete the four files, `systemctl daemon-reload`, `busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig` |
| many devices | the installer's existing floors: `fs.inotify.max_user_instances=8192`, `max_user_watches=262144` | |
| the store view per account | `frostline_store.py attach` and `frostline-store@UID.service` | `detach --for-good`, disable the unit |
| whose store it is, on a disk without idmapped mounts | `frostline_store.py prepare` writes `/etc/frostline/store-owner` | uninstall with the shared parts |
| Linux 6.12 (Landlock ABI 6), 6.5 (`SO_PEERPIDFD`), 5.12 (idmapped mounts), systemd | the kernel | |

**Not needed any more:** the AppArmor profile, `kernel.apparmor_restrict_unprivileged_userns=0`, and any user-namespace setting
(`user.max_user_namespaces` may be 0). `userns-setup.sh` removes what round 1 wrote.

Ports: measured on a lab as an ordinary account, `127.100.9.9:80` and `:443` bind with the sysctl above and refuse without it; port 79 still
refuses. Forwarding itself (the root `forward-run` supervisor, `SO_MARK` and the nftables guard) is not part of the service yet: the
single-account listener belongs to the core, and the team arbiter keeps the marks (design §3.5 R2).

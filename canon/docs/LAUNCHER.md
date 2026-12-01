# The launcher, the account's namespace and the shared store

How a device runs for an ordinary account that has no sudo rules, and what the host has to allow. Design: `DESIGN-tenancy.md`
(§4 P2). Code: `stack/tools/frostline_launch.py` (the launcher), `frostline_store.py` (the store), `runtime/ui-runtime-inputs/store_trust.py`
(the one trust rule).

## What it is

One user and mount namespace per account ("the holder", unit `frostline-ns.service` in the account's own systemd manager). It maps
only the account's own uid and gid, so nothing in it can touch another account's files. Inside it the box looks like the installed
layout the runtime already assumes:

| Path inside | What it is |
|---|---|
| `/var/lib/frostline` | the account's real state folder (`~/.local/state/frostline`), bound there. Cache keys and seals contain this path, so it is the same for every account and the shared store can be used by all |
| `/opt/frostline-kits/<id>` | the kit, a read-only bind of itself, listed as trusted |
| `/var/lib/frostline/{cache/runtimes,derived,machine.json}` | the shared store's folders, read-only, from the account's idmapped view of the store |
| `/var/lib/frostline/{protected/views/KEY,protected/dyld/KEY}` | the views and dyld caches this account built and the administrator published: read-only, from the account's own idmapped view `<store>.d/<uid>.own` of `<store>.a/<uid>`, which no other account's namespace mounts |
| `/etc/frostline/*` | a read-only tmpfs the launcher writes: `state`, `home`, `user`, `wrapper`, `userns.json` (the record of what is trusted), and the admin's `run`, `frame-step`, `ksm` when root-owned |

`user.max_{user,net,ipc,uts,cgroup,time,pid}_namespaces` are `0` inside it: nothing in the namespace, a device or anything else, can create
another user namespace or any other kind except a **mount** namespace, which a device tree needs.

## The launcher's operations (all fixed; nothing is mounted or run because an argument names it)

| Operation | What it does |
|---|---|
| `up --state DIR` | starts the holder (a transient unit of the account's manager), idempotent |
| `hold` | the holder itself: builds the namespace, then serves the three mount verbs below on `$XDG_RUNTIME_DIR/frostline-ns/mount.sock` (0600, the account's uid only) |
| `core --state DIR -- ARGS` | joins, drops every capability, execs the kit's `libexec/frostline-core` in place (socket-activation fds and pid survive; no `no_new_privs`) |
| `supervise … -- ARGS` | a device launch unit's first process: joins, makes a mount namespace of its own in which it masks the core's private staging at both paths of the state and hides the home folder (the state's second path is made inside the hidden home, so the core can read the mask's whole mount chain), keeps `CAP_SYS_ADMIN` as an *ambient* capability for one program (`frostline_tree.py host`), which starts only the launcher's `tree` |
| `tree -- PROGRAM` | the supervisor's child: a private mount namespace and its own IPC namespace (SysV shared memory and queues of the account's session are not the device's) and its own `devpts` instance (the account's terminals are not in it) for one device tree; hides `/run/user/UID`, the user manager and buses, the state's private folders; private `/tmp`, `/var/tmp`, `/dev/shm`; cgroup files read-only (a tree cannot move itself out of its unit); Landlock (needs ABI 6, Linux 6.12: signals and abstract unix sockets are scoped); drops every capability and sets `no_new_privs`; its environment is `PATH`, `LANG` and the launch's own variables, nothing of the account's session |
| `enter … -- PROGRAM` | joins, drops every capability, execs a kit tool (for a unit's `ExecStopPost`) |
| `selftest`, `status`, `down` | the installer's check, a report, a stop |

The mount verbs (`mount --bind -o ro VIEW TARGET`, `tmpfs PREFIX BYTES`, `umount PATH`) are the three the root helper
`frostline_mount.py` made through sudo, with the same checks (paths below the state folder, names of the launch's own folders, the
account as owner, no link components): `run.sh` and the supervisor call that helper as a client, which asks the holder.

## Why the AppArmor permission is narrow

Ubuntu 24.04 (`kernel.apparmor_restrict_unprivileged_userns=1`) gives a user namespace made by an unconfined program no
capabilities. `install/apparmor/frostline-launch` gives `userns` to one file, the kit's root-owned `frostline_launch.py`.

- The launcher does fixed operations; it has no way to run a program of the caller's choice with a capability.
- Device code inherits the label but cannot use it: the namespace refuses a nested user namespace, and a process without
  `CAP_SYS_ADMIN` in the holder's namespace cannot join it again (`setns` needs it).
- Before it enters, the holder checks that the kit is root's and that no parent of it can be written by anyone else.

Known residual, stated plainly: any local account can run the world-executable launcher under the profile's label, and so create a
capable user namespace of its own, on a host where the profile is installed. Two ways were found: `LD_PRELOAD` (AppArmor does not set
`AT_SECURE` when an unconfined program execs a profiled file, so the dynamic loader honours it), and ptrace (a parent that calls
`PTRACE_TRACEME` and then execs the launcher steers it, which Yama scope 1 allows). The effect is the same as the sysctl fallback below
for every account of the box, not only the one the install is for; what a namespace like that can do is what `kernel.apparmor_restrict_unprivileged_userns=0`
already allows on hosts that never had the restriction. A statically linked first stage does not close the ptrace way. The fix
that does is a root-owned socket-activated service that builds the namespace for the peer's uid (no profile on a user-runnable file);
it is tracked in FROM-tenancy-p2.md. Install the profile on a host only when that trade is acceptable; otherwise leave the
restriction on and use a dedicated box. The launcher clears `LD_*` and `PYTHON*` before it execs anything.

Where the profile cannot cover a host, `userns-setup.sh` writes the one documented fallback,
`/etc/sysctl.d/61-frostline-userns.conf` with `kernel.apparmor_restrict_unprivileged_userns = 0`. That is a box-wide switch that lets
any program create a capable user namespace; reverse it with `rm /etc/sysctl.d/61-frostline-userns.conf` and
`sysctl -w kernel.apparmor_restrict_unprivileged_userns=1`. Remove the profile with `apparmor_parser -R /etc/apparmor.d/frostline-launch`.

The launch unit itself carries `NoNewPrivileges=yes`: every process of a device, the supervisor included, has `no_new_privs`, which is how
the core tells a device process from the account's own (it refuses a caller that has it).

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
  only after that succeeded (a view's identity is made again while it is still in the staging folder). It refuses a file with other links, a device, a socket or a pipe, a mount inside the key, a tree deeper than
  200 folders or with more than 3 million entries, and removes what it moved; it needs `fs.protected_hardlinks=1` and takes a lock so two
  publishes do not meet. It records each view's tree identity again (making the files root's changes their ctime, and the integrity check
  20 s into a launch compares it), reading `record.json` through the view's descriptor without following a link. A descriptor the account
  still holds open on a file keeps its write access to that file: run it with the account's devices down; the exposure is the account's
  own published layers, nobody else's.
- `frostline_store.py attach --account NAME` makes `<store>.a/<uid>` (root's, 0700, tied to the account's name: a uid that a new account reuses after the old one was removed gets a fresh folder, the old one is moved aside) and `<store>.d/<uid>` (the store) and `<store>.d/<uid>.own` (its published folder), read-only **idmapped** binds (root → the
  account's ids). Inside it every file shows as the account's own with the mode it was built with, which is what the runtime's checks
  of its layers (owned by the user, receipts 0600, views 0700) were written for: they hold unchanged. The launcher refuses a view that mountinfo does not show as read-only, idmapped and a bind of the right source.
- The kit and `/etc/frostline` (root's files, which cannot be idmapped to uid 0 in a one-uid namespace) are checked with
  `store_trust`: inside the namespace root's files show as uid 65534, so "root's" means "on a read-only mount the launcher recorded in
  `/etc/frostline/userns.json` after it checked, before it entered, that the path and every parent are root's and closed to others".
  Outside the namespace the old rule (`st_uid == 0`) is unchanged.

## What a device can and cannot reach (and the residuals)

A device tree runs as the account's uid inside the namespace, with no capability, `no_new_privs`, Landlock (filesystem, signals and
abstract sockets scoped), the home folder, `/run/user/UID`, the system bus, the state's private folders and the container sockets
(`docker`, `podman`, `containerd`, `libvirt`, `lxd`, `incus`) hidden, private `/tmp`, `/var/tmp`, `/dev/shm`, its own IPC namespace and pty
instance and POSIX queue mount. What it still shares with the account, by design or because a user namespace cannot change it:

- **Supplementary groups.** A one-uid namespace cannot drop the account's groups (`setgroups` is denied), so a device keeps the file access
  they give. The sockets above are covered; `/dev/input` is hidden; other group-owned devices (`kvm`, `video`, `render`, `adm` logs) are
  not. Do not put an account that runs devices in a group whose files it should not hand to an app.
- **The network.** The device shares the host network namespace (it needs Metro and the forwards on 127.0.0.1): it can connect to the
  account's other localhost services and to other accounts' (a browser debugging port, a dev server). A Landlock connect allowlist is
  the planned fix (needs ABI 4 or newer).
- **`/proc`.** `cmdline` and `status` of the host's processes stay readable (a PID namespace is refused with the other kinds).
- **Group sockets made later.** The folders of those daemons are covered when they exist at start; `/run/docker.sock` sits in `/run` itself, so a
  docker daemon that restarts after a device started makes a socket the device can reach. An account in the `docker` group is root on
  the host whatever the device does: keep device accounts out of it.
- **Open descriptors of a published tree**, above.

An upgrade restarts the holders (`up` replaces a holder made for another kit) and needs `frostline_store.py attach` run again once, for the account's
own folder; a launch before that is refused with the command to run.

## What the host needs

| Need | How | Reverse |
|---|---|---|
| AppArmor profile (Ubuntu 24.04) | `userns-setup.sh` loads `/etc/apparmor.d/frostline-launch` | `apparmor_parser -R`, delete the file |
| fallback if the profile cannot do it | `/etc/sysctl.d/61-frostline-userns.conf` | delete, `sysctl -w kernel.apparmor_restrict_unprivileged_userns=1` |
| mount points `/var/lib/frostline`, `/etc/frostline` | made by `userns-setup.sh` (empty, root's) | remove |
| privileged ports | `net.ipv4.ip_unprivileged_port_start=80` in `/etc/sysctl.d/62-frostline-ports.conf` (box-wide; 1-79 stay root's; `--no-low-ports` skips it) | delete, `sysctl -w net.ipv4.ip_unprivileged_port_start=1024` |
| many devices | the installer's existing floors: `fs.inotify.max_user_instances=8192`, `max_user_watches=262144` (the namespace inherits them) | |
| the store view per account | `frostline_store.py attach` and `frostline-store@UID.service` | `detach`, disable the unit |

Ports: measured on a lab as an ordinary account in the namespace, `127.100.9.9:80` and `:443` bind with the sysctl above and refuse
without it; port 79 still refuses. Forwarding itself (the root `forward-run` supervisor, `SO_MARK` and the nftables guard) is not part
of the launcher: the single-account listener belongs to the core, and the team arbiter keeps the marks (design §3.5 R2).

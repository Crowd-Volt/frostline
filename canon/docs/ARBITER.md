# The arbiter: team mode as per-user cores plus one root service

Design: `DESIGN-tenancy.md` §3 B, §4 P3. Code: `stack/tools/frostline_arbiter.py` (the operations), served by the namespace service
(`frostline_nsd.py`, root, socket-activated; LAUNCHER.md says how it learns who a peer is). Go side: `go/cli/arbiter` (the client),
`frostline team` (the root and admin CLI), `go/cli/serve` (each member's own serve).

## What a team box is

Every member is an ordinary account with its own core, its own state (`~/.local/state/frostline`), its own serve and its own devices.
The OS separates them: uids, home folders, user slices, the core socket in the member's `$XDG_RUNTIME_DIR` (0700). There is no
shared core, no service user, no owner record, no `acting_for`, no member-scope rule in the engine.

What is shared is **scarce** and lives in the arbiter, a set of operations of the namespace service:

* **membership** (`/etc/frostline/team.json`, root's): who may use this box's devices, each member's serve port, forward address range and device slots; who is an admin.
* **device slots**: a member holds one slot per running device (a `supervise` spawn); the box has a cap, and so has each member.
* **forward leases and privileged ports**: the arbiter holds the box's forward guard (nft table, `SO_MARK`) and binds the listener a
  device dials, then hands it to the member's forward agent.
* **the admin listing**: a read-only view of every member's slots (who runs what, since when).

A box with no `team.json` is a personal box (an account's forward range is then its uid modulo 99, so two accounts that attach never share one): no member check, no slot cap beyond the core's own, forwards are bound by the core's
agent itself. Nothing else differs: one way to run a device for a person, and a team is several persons plus these four things.

## `/etc/frostline/team.json`

Root-owned (uid 0), mode 0644, strict JSON, at most 64 KiB, written atomically by the arbiter only (`team.*` operations). Readers
refuse a file that is not a regular file owned by root or that others can write.

```json
{"v": 1, "box_slots": 24, "members": {"alice": {"uid": 1001, "port": 7401, "net": 0, "slots": 6, "admin": true}}}
```

* `net`: 0..98, unique. The member's device addresses are `127.(100+net).X.Y`: ranges never overlap, so no device name a member picks can land on another member's address. On a box of one account the account is `net` 0. The namespace service writes it into the account's record (`/etc/frostline/userns.json`, `net`), where its core and agents read it.
* `port`: 7401..7499, unique. The member's serve listens there (the one address of `/etc/frostline/serve-listen`, else the tailnet
  address, else loopback).
* `slots`: the member's running-device cap; `box_slots`: the box's. A cap of 0 refuses every launch.
* `admin`: may list every member's devices and members (read-only). Starting or stopping another member's device is root's alone.

## The wire

**Two sockets.** The shared socket (`/run/frostline-nsd/nsd.sock`, 0666) serves every account's own operations. The operations that change the team
(`team.add`, `team.remove`, `team.set`, `team.enroll`, `team.sync`, the "root" rows below) are asked of the **root socket**
(`/run/frostline-nsd/root.sock`, 0600, owned by root: a member cannot open it) by `sudo frostline team ...` and by the installer, and the shared socket
refuses them with `permission` even from root. The root socket serves nobody but root, and it is accepted before the shared one (a member who keeps the shared socket busy cannot hold root's operations back;
the box-wide worker cap does not apply to it). A kit older than this one has no root socket, and its service listens on whatever socket systemd hands it
first: going back across (`frostline update --rollback`), the installer ends `frostline-nsd-root.socket`, and the serve and
broker units that kit does not ship, before the older kit's setup runs. Installing an older release's tarball by hand runs that
release's installer, which does not know the socket: `systemctl disable --now frostline-nsd-root.socket` first.

The namespace service's wire (`frostline_nsproto.py`): a 4-byte big-endian length, a JSON object (at most 1 MiB), requests
`{"v":1,"op":NAME,...}`, replies `{"ok":true,...}` or `{"ok":false,"err":TEXT,"code":CLASS}`. A descriptor rides (SCM_RIGHTS) on the
first byte of a message: a request's on the first message, a reply's on the reply it belongs to. The service takes the peer's identity
from the kernel (`SO_PEERCRED`, `SO_PEERPIDFD`); a message never names who is asking.

Peer classes: `root` (uid 0), `device` (a process of a device unit: cgroup `ios-linux-app-*` or any thread with `no_new_privs`) and
`account`. **A device process asks for none of the operations below** (its slot is the one it already holds). In team mode every
operation but `hello`, `team.show` needs the peer to be a member (or root).

Error codes added by the arbiter: `not-member` (the account is not on the team: ask an administrator to run `sudo frostline team add
NAME`), `slots` (a cap is reached; the text says which and how many), `exists`, `no-such-member`, `bad-name`, `bad-request`,
`forward` (a forward lease refused; `kind` says why, as the forward agent's refusal kinds did), `member-busy` (remove: devices up).

| op | who | request | reply |
|---|---|---|---|
| `team.show` | any account | `{}` | `{"team":false}` or `{"team":true,"member":{name,uid,port,net,slots,admin},"held":N,"box_held":M,"box_slots":K}` |
| `slot.status` | member | `{}` | `{"free":true}` or `{"free":false,"code":"slots","why":TEXT}`, plus `held`,`slots`,`box_held`,`box_slots`, and the caller's memory share: `memory_high` (bytes), `memory_devices` (past that many a slot is refused like the caps; an upper bound for light apps, not a fit: a large app can need about 4.5 GiB a device), `members`, `total_slots`, `box_memory` (the runtime cannot read `team.json`; no other member is named). `pressure` when the caller's user slice exists: `psi`, `samples`, `memory_current`, `memory_high`, `memory_some_avg60`, `io_some_avg60`, `peak_avg60_1h`, `high_events_5m` and `warn` (one plain line, empty unless the slice hit `memory.high` in the last 5 minutes and stalled at least `PRESSURE_WARN_PCT`, provisionally 25, of the last minute). The tick samples every member that holds a slot once a minute into `/run/frostline-nsd/pressure/UID.json` (an hour, root's, gone at reboot); the caller sees only its own sums. What `up` asks before it prepares a launch; the enforcement is `spawn supervise` |
| `devices.list` | member (own) / admin and root (`"all":true`) | `{"all":bool}` | `{"devices":[{member,uid,unit,device,pid,since,kind}]}` (`device` is what the supervisor reported: a label, not a proof) |
| `team.ls` | root, admin | `{}` | `{"box_slots":N,"members":[{name,uid,port,net,slots,admin,held,serve}]}`, `serve` = `active`, `enabled` or `off` (the member's `frostline-serve.service`) |
| `team.add` | root | `{"name":NAME}` | `{"member":{name,uid,port,net,slots,admin,pin,serve}}`: idempotent; see below |
| `team.remove` | root | `{"name":NAME,"force":bool}` | `{"removed":NAME,"ended":{"devices":N}}`; refuses while a device is up unless `force` |
| `team.set` | root | `{"name":NAME,"slots":N?,"admin":bool?}`, `{"box_slots":N}`, or `{"box_slots":N,"init":NAME}` (a personal box becomes a team box with NAME its first admin; refused with `busy` while another account runs devices) | the member / `{"box_slots":N}` |
| `team.enroll` | root | `{"name":NAME,"action":"mint"\|"revoke","value":TEXT}` | `{"result":JSON}`: the member's own front's `_team-enroll ACTION VALUE` (it asks the member's core `_enroll ACTION VALUE`), run in the member's own user manager |
| `forward.lease` | member | `{"device":NAME,"id":ID,"port":P,"name":HOST?,"localhost":bool}` | reply carries one descriptor (the listener) `{"addr":A,"high":H}`; the connection is then the lease's control channel (below) |

`team.add NAME` (as root, idempotent): validates the account (a real login, uid 1000..59999, not root, name `^[a-z_][a-z0-9_-]{0,31}$`),
assigns the lowest free port and `net`, attaches the member's views of the shared store, turns lingering on, makes the member's
serve directories and TLS identity **as the member** (`<kit front> _serve-identity`, prints `{"pin": HEX}`), and enables and starts the
member's user units `frostline-serve.service`, `frostline-mcp-broker.socket`, `frostline-forward-broker.socket` (as the member, in its
own user manager). `team.remove NAME`: takes the member out of `team.json` FIRST (every later request of it is refused at once; nothing it does to its own manager can keep it a member), then ends everything from root's side, each step reported and none stopping the rest: its supervisors and slot holders (SIGKILL through pidfds), `systemctl stop user@UID.service` and a kill of its slice through the system manager, its namespace, its store view and boot unit, its slice limits, lingering. Its home and state stay, untouched. Teardown works by uid, so a deleted or renamed account is cleaned up too.

### Slots

**A refused slot answers at once.** `frostline up` asks `slot.status` (and `devices.list` for the caller's own devices) before it installs or stages anything
(`go/adapters/slots`, `ports.SlotGate`), so a member at its cap or a box at its cap is told in milliseconds, not after the launch waited for a
supervisor that never started: `busy` (the member's own cap; the answer names the limit, the counts and the devices it runs) or `full` (the box's), both
exit 4 with `reason: slots`, `held`, `slots`, `box_held`, `box_slots`, `devices`. A member under both caps who is at its memory share's device bound (`memory_devices`) is told `full` with `reason: memory-share`. An account that is not a member gets `permission` and the command that adds it: the front says so for every core call and for `setup` before it wakes the account's core socket, and `team add` clears whatever an earlier try left failed.
A device that is up already takes no new slot, so a repeat `up` of it is the launch's own answer. A box that is not a team, or a service that cannot be asked, has
room by this check: the spawn below is the enforcement.

**A refusal at the spawn answers within seconds too.** Several `up`s at once all pass the check while slots remain; the spawn gives the last ones and refuses the rest.
The refused unit's launcher (`frostline_launch.py supervise`) writes the refusal into the launch's controller (`spawn-refused.json`, through an `enter` of
`frostline_launch.py _refusal`: the controller is a path of the account's namespace), and the core's supervisor, which looks for it at every turn of its
wait for the first UI, fails the session with the refusal's words (`failure_kind: slots`). `up` then answers in the class its own check gives: `full` or `busy`, exit 4,
`reason: slots` (or `memory-share`) and a `next` that raises the limit (without the check's counts and device list). A unit that ended before its worker ran with no record (its ExecStopPost's
`unit-cgroup.json`, and none of `worker.stdout`, `worker.stderr`, `completion.json`: the service opens the first two in the supervise child) fails the same way, as `launch-failed` naming the unit's journal. (lab 7, 12-07: four of eight
concurrent `up`s had waited 300 s each for a worker that was never started.)

`spawn` of kind `supervise` (the first process of a device unit) is a slot: in team mode the service takes the member's and the box's
count under one lock, **before** it forks, and refuses with `slots`. The slot is held by the worker for as long as the supervisor runs
and is gone when the connection ends (the worker kills its child when the connection closes, so a slot never outlives its supervisor).
The table is `/run/frostline-nsd/slots/<uid>/<worker pid>` (JSON: `start` = the worker's start time, `unit`, `device`, `since`);
a stale entry (that pid with another start time) is swept by the next count. `supervise` accepts `"device": NAME` (a label for the
listing). A box of one account records its slots too (no cap): the listing and the forward lease read them. The runtime's own chores (`bgcache`, `bgls`: the shared-cache build) are listed but never count against a member's cap or the box's; a chore runs one at a time per member and not at all for a member with 0 slots. **Slots are fairness, not a boundary**: an account can run a process tree without asking for one. The hard bound is each member's user slice, set by the arbiter from its share of everyone's slots (`MemoryMax` its share of 90% of the box, so all shares together stay under it, `MemoryHigh` a tenth under it, `TasksMax`).

### Ceilings and running work (round 4)

A ceiling is the kernel's bound: a slice that is over its `MemoryMax` with nothing left to reclaim has a process ended. So **a ceiling is never lowered under what the member runs.** `slice_usage` is the member's anonymous + shared + kernel memory (cached file pages do not count: they are dropped when the ceiling falls); a ceiling in force is replaced by a lower one only when that use is under the new `MemoryHigh`; a higher one is always applied.

* `team set NAME --slots N` of the member itself **is refused** when the new ceiling would not fit: `slots-in-use`, naming what runs ("alice runs d1, d2 (6.1 GiB in use): 1 slot would give alice a 1.5 GiB ceiling and the kernel would end it. `frostline down` alice's devices first, or keep at least 3 slots"). Nothing is saved or applied. (Refusal rather than a deferral, because the administrator asked for one thing and a registry that says 1 slot while the ceiling says 7 GiB is two answers; the next try after the devices are down succeeds.)
* The other members' ceilings move too (a share depends on everyone's slots; so does a join or a leave). Those are **applied when they fit**: a share that fell under a member's running work waits (`team set` says so in `waiting`, `/run/frostline-nsd/slices.deferred` holds the list) and the service's tick (30 s, and once when it starts) applies it as soon as it fits. The wait is never longer than the member's work; the cost is that the box's ceilings may add up to more than 90% for that time.

### The shared-cache build (round 4)

The build of a new cache key peaks above 17 GiB in the member's own manager; a member's share of a 32 GiB box with four members is 7.5 GiB, which gave the launch unit 5.4 GiB, so the kernel killed the build (and the holder said `building` until the 1700 s bound of its launch ran out). The ceiling bounds a member's devices; the build is the box's one-time work and is asked for as such (`build.lease`, `frostline_buildlease.py`, a member operation of the same service):

* **One build at a time on the box**, whoever asks: an flock held by the service's worker for as long as the lease lasts. The others wait, told whose build runs first (`wait` and `status` show it as `waiting`).
* **It starts when the box has the memory**: `MemAvailable` of at least 20 GiB (or 70% of a smaller box). Until then it waits, naming how much is free and who runs devices. The build's wait is bounded (40 minutes), then the build ends as `failed` with that message.
* **While it runs, its member's slice ceiling is 22 GiB** (or 90% of a smaller box): the launch unit then gets 20 GiB, the cap `unit_memory_max` always had. The other members' ceilings stay. The lease is the connection: the holder's death (SO_PEERPIDFD), the connection's close, the member's removal, or the end of the build puts the share back (where it fits; the tick does it otherwise). A service that restarts makes every ceiling again.
* **Bounds the service itself keeps** (a member's own client is not trusted to): a lease lasts 30 minutes at most; the lock's holder waits 25 minutes at most for the memory; an account has one `build.lease` request at a time (so a queue of connections is not a way to take the turns); a member paused or removed while it waited gets no ceiling. When a lease ends, the ceiling goes back to the share where it fits; what does not fit yet waits for 10 minutes (the member's use started before the allowance ended), then it is the share whatever runs: the build's allowance is not a place to keep other work. Every change of a ceiling runs under one lock (`slices.lock`), and a lease record is dropped as stale only while nobody holds the build lock.
* **A killed build ends as `failed` at once.** The build worker watches its launch unit (`memory.events` `oom_kill`, or the stop hook's record when the unit is gone); on a kill it ends the launch and records `failed` with the unit's limit and peak and "Fix: frostline setup". The lock goes with the worker. A box without the service, a personal box, or a service that does not know the operation runs the build as it always did.
* The box's memory stays the box's: the build is the largest process on the box, so a global shortage ends the build, not a member's device (the kernel picks the biggest). Members' ceilings still bound everything else.

### Forward leases (replaces `frostline_mount.py forward-run`)

`forward.lease` is what the forward supervisor used to be. The service (root) computes the address itself from the member's `net`, uid
and the device name (`device_address(net, uid, device)`: 127.(100+net).x.y, never from the message), binds `ADDR:0` with `SO_MARK` 0x464c, puts `fwd:` rules for `ADDR:port` in its nft table
(DNAT to the listener's high port) and replies with the listener descriptor. Over the same connection the agent speaks the old control
protocol: `R` (activate: the rule is added only now, after the agent's own checks), then, for `--localhost`, one line per device unit to
attach the localhost redirect. The lease ends when the connection closes or its holder dies: the rules are deleted, then the listener
is closed. The box guard (reject unmarked listeners on `127.100.0.0-127.199.255.255`) is asserted by the service at start and on
every `forward.lease`; per-member limit 8 forwards, per box 128. A box of one account leases the same way (one way): the account needs a live namespace here, and is `net` 0; no other account is given a lease.
A lease ends when the agent's process ends, when the member leaves the team (checked every few seconds), or when the rules are taken away.

## The member's units (user units, `/etc/systemd/user`)

| unit | what |
|---|---|
| `frostline-serve.service` | `<kit>/libexec/frostline-client/frostline-linux-arm64 serve`: the member's HTTPS front. Reads its port from `team.json` (a personal box: 7400) |
| `frostline-mcp-broker.socket/.service` | `%t/frostline/mcp.sock` (0600): the one place a served `frostline mcp` session starts; accepts only the member's own serve unit |
| `frostline-forward-broker.socket/.service` | `%t/frostline/forward.sock` (0600): runs the forward agent (no sudo: `frostline_launch.py enter -- python3 -B frostline.py ... _forward-agent ...`), which asks the arbiter for the lease |

**A personal box's laptop** uses these units too. The installer writes them but switches none on: the owner runs
`frostline serve invite [--host HOST]` from their own direct shell (never as root, never from an agent, Code Mode, an
extension, a forced ssh command or serve itself), which enables and starts the three for that account, waits until the
serve shows the account's TLS key on its port, and mints one invite through the account's own core (`_enroll mint`, the
same code a member gets from `team invite`: one use, 24 hours). The laptop logs in with `frostline login INVITE`. A team box
refuses `serve invite`: its invites are the administrator's. `serve invite --revoke ID` withdraws an unused code; a
login already made is ended with `frostline token revoke NAME`. An upgrade restarts the units that are on.

## A 4.38 team box

The move of a 4.38 team box to per-member cores (P5) shipped in alpha-4.38.33's installer. This release refuses such a box before
any change: install alpha-4.38.33 first, then this release.

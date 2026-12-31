# Device control protocol (ctrl socket)

This protocol runs between a native caller of the service user and the parked Go supervisor of one device session. Callers are the
CLI and the core's tap path. The server is `ctrlserver.go`, `ctrlproto.go` and `ctrldispatch.go`; the core reaches it over its control
channel (`canon/go/adapters/ctrlchan`; the Python `frostline_ctrl_sock.py` is retired). This file is the contract. Version 2 (the request-ID log, root ruling 17) is specified here
before it is built, so the core side (W2-tap) can code to it.

## Transport

- **Endpoint.** `STATE_ROOT/control-socket/<sha256(key)[:24]>.sock`, one directory for every device on the box.
  - `STATE_ROOT` is the state root (`/var/lib/frostline` when installed), not a device's state directory. nsguard
    creates `control-socket` before a guarded tree starts and hides it from every guarded tree.
  - The socket has mode 0600 and sits in a 0700 directory owned by the service user.
  - `key` is `[session id, boot id, t_up, supervisor pid]` as compact JSON (`_control_session_key`).
  - Callers address the socket through `/proc/self/fd/<dirfd>/<name>`, and no path component is followed as a symlink.
- **Publication.** The public name can only ever refer to the server's own socket inode, already 0600:
  1. The server binds under a private random name (`.<16 hex>.tmp`) and opens that name `O_PATH`.
  2. It listens, and proves the opened inode is its socket: a connection made through the descriptor must arrive at its
     listener.
  3. It sets the mode through the descriptor.
  4. It links the public name to that descriptor's inode (`linkat` of `/proc/self/fd/N`, never a pathname), then removes
     the private name.

  Teardown removes a name only while it is still that inode. Stale private names count as endpoints for reclaim.
  Residual: Linux has no unlink by descriptor, so teardown's identity check and unlink are two calls. The directory is
  0700, owned by the service user, and hidden from guarded trees.
- **Peers.** The server admits a connection only when all of these hold. Any check it cannot make refuses (fail closed).
  - The peer has the service user's uid.
  - Every thread of the peer has NoNewPrivs 0: a native process, never a device or extension sandbox. One inspection
    enumerates the task list, reads every thread's status, and enumerates again:
    - **refused at once** (never inspected again): the task list cannot be read whole or holds 4,096 threads or more,
      or a status cannot be read for any reason but the thread having ended, or its NoNewPrivs line is missing, cut off,
      or not 0;
    - **unstable** (inspected again): a thread ended during the inspection, or the list changed between the two
      enumerations (a Go peer's runtime starts threads);
    - at most 5 inspections: only a complete, stable inspection with every thread native admits, and five unstable ones
      refuse.
  - The server's own check that it is not sandboxed reads PR_GET_NO_NEW_PRIVS: an extension-started supervisor inherits
    the flag on every thread.
  - The peer is not in a device app's cgroup (`ios-linux-app-*`), and its cgroup can be read.
  - The peer's pidfd is still live after those checks.
  - **Every frame is the peer's.** The listener sets `SO_PASSCRED`, so each read carries its writer's credentials. A
    frame written by any process other than the accepted peer (a connection handed to a child, say) closes the
    connection, as does a frame read after the peer's pidfd reports it exited.

  A refused peer gets a close and reserves nothing. The client also checks the server: same uid, the supervisor pid
  recorded in the session, and native.
- **Framing.** Each frame is a u32 big-endian length followed by one strict JSON value:
  - duplicate keys, NaN and Infinity, lone surrogates and trailing data are refused;
  - a request is at most 4 KiB (a `plan` at most about 346 KiB: its steps in base64), a reply at most 8 MiB;
  - the length is checked before the body is read;
  - a malformed frame closes the connection, with no reply;
  - request ids strictly increase per connection: a repeated or smaller id closes it.
- **Limits.**
  - Connections: 8 per server, at most 5 per peer process.
  - Work: 2 observer or tap calls in flight per device. Further calls wait up to 3 s, then get `busy` with nothing sent.
    The wait also ends when the server stops (`no-session`, nothing sent).
  - Each call has one 25 s budget from its arrival (a `plan` has its `await_ms` more). It covers the wait for a work slot, every lock wait and every mailbox
    step. Directory enumeration is capped at 4,096 names.
  - Idle: 5 s per frame.
  - **Shutdown.** It cancels the calls in flight and drains them for at most 3 s. It then closes every connection in both
    directions and removes the endpoint.
  - **Publication checks.** The deadline and the cancellation are checked inside every bounded scan (mailbox name
    probes, context rows). A mailbox command or plan is written only after the deadline, the cancellation and "the
    pinned frames directory is still the live one" are checked once more, right before the write.
  - **Before and after the write.** Before it, a failure sends nothing. A tap's screen refs expire only after those
    checks, immediately before the plan is written. After the write, the command was sent: a later failure leaves the
    outcome unknown, and the reply says so (`outcome-unknown`, or an error whose `data.sent` is true).
  - **Locks.** Mailbox locks and work slots are released by `defer`, so a recovered fault never keeps one.

`plan` is the core's `swipe`, `key` and `back`. It uses the request-ID log of a version-2 `tap`: the ID enters the log before
the plan can be written, one ID publishes at most one plan, and after publication anything but the injector's `done`
is `outcome-unknown`. `await_ms` 0 returns as soon as the plan is published, for a frame-step take that holds the device
clock and runs the plan at its next step.

## Guest files

Every file under a device's frames directory is guest-writable. The server reads and writes them by one rule set
(`openRegular`; the same rules as `canon/go/adapters/guest`, GUEST-INPUT.md, #1418):
- The name is a single component, resolved with `openat2` beneath the pinned directory: no symlinks, no magic links, no
  mount crossings. It is opened `O_PATH` first, so a FIFO or a device node is never opened for I/O.
- It must be a regular file with exactly one link, on the directory's filesystem, owned by the service user. It is then
  reopened (`O_NONBLOCK | O_NOCTTY`) through the checked descriptor, never by name.
- Reads retry EINTR and short reads; any other read error fails the read.
- A guest JSON file is read up to its limit and must be one strict JSON value: no duplicate keys, valid UTF-8, no lone
  surrogates, bounded depth.

## Messages (version 1)

Request: `{"jsonrpc":"2.0","id":N,"method":M,"params":{...}}`, optionally with `"v":V`. N is an integer from 1 to 2^53-1,
unique per connection. Each request gets exactly one reply: `{"jsonrpc":"2.0","id":N,"result":{...}}` or
`{"jsonrpc":"2.0","id":N,"error":{"code":C,"message":S,"data":{...}}}`.

| method | params (exactly these) | result |
| --- | --- | --- |
| `ping` | `{}` | `{"session": key}` |
| `tree`, `look` | `all_nodes` bool, `hit` bool; optional `wait_ms` integer 1..25000, `reader` integer 1..2^31-1 | the observer's reply: `status` string (≤ 64 chars) and optional `nodes` (≤ 50,000 objects) |
| `tap` | `x`, `y` finite numbers in [-4096, 4096]; `hold_ms` integer 0..10000 | `{"plan": n, "injector": "done"}`; `outcome-unknown` when the injector ended the tap with any other word |
| `present_wait` | `after` uint64; `timeout_ms` 1..1000 | `{"count": n}` once the activity count differs from `after`, or `{"count": null}` on timeout. The wait ends on DisplayHost's write of the count to `display.tick` (an inotify watch, armed before the first read; the count is re-read under the page's seqlock, so the write is only a hint), with a bound of 250 ms between reads; a device without `display.tick` is sampled every 10 ms. |
| `plan` (version 2 only) | `rid`, `epoch`, `generation` as a version-2 `tap`; `await_ms` 0..3600000; `steps` base64 of 1..8192 whole 32-byte plan steps (down, move, up, key down, key up, touch frame, finger), finite points | `{"plan": n, "injector": "done"}`, or `"queued"` when `await_ms` is 0 |

A `tree` or `look` that gets no answer in the text-command timeout fails with `timeout` and data saying where the time went (soak 11-25: a timed-out read was nearly always not started by the app's main thread). `read_state` is `no-pickup` (the observer never claimed the command: no `.taken`), `queued` (claimed, but the app's main thread has not started it: no `.started`; busy or blocked, nothing here measures the host's load), `blocked` (the same, and the command before it was also claimed, never started and never answered: the main thread has not started two reads in a row, so a relaunch comes first) or `walking` (started, not finished). The data also has `taken`, `started`, `waited_ms`, `text_cmd`, `read_why` and `next`, and `queued_ms` (the observer's own measure of the queue time, from the `.started` mark) when the mark carries one. `.taken` is judged with `lstat`, as the Python reader does. The mark is written by the guest: only a regular file counts, it is opened once without following a link (its modification time and bytes are that one file's), at most 256 bytes are read, a duplicate key or a `queued_ms` that is not a finite number from 0 to 86,400,000 is left out, and the walk time in `read_why` is clamped to the wait. A consumer rebuilds its own sentence from `read_state` and the numbers; `read_why` is for people reading the raw reply.

Error codes: `busy`, `timeout`, `unavailable`, `no-session`, `session`, `usage`, `not-found`, `device-failed`,
`internal`, and `outcome-unknown` (a command was sent, then the server stopped before its answer). Version 2 adds
`stale-epoch`, `stale-session`, `duplicate` and `tombstoned`.

- `unavailable` and `no-session` mean nothing was sent. On `unavailable` (a relaunch or generation switch in progress) the
  CLI serves the call through the file route instead.
- On a `tap`, any reply other than a result (an error, a lost connection or a timeout) does not tell the caller whether the
  tap was injected. The CLI never falls back to the file route for a tap whose request was written.

## Versions

- A request without `"v"` is version 1. The server answers version N and N-1, today 2 and 1. A version-1 request is answered
  in the version-1 shape.
- A version outside that range closes the connection. The caller learns the server's version from `ping`, which in version 2
  replies `{"session", "v", "epoch", "generation", "plan", "facts", "looks"}`. `plan` is the version of the "plan" method the server
  takes (1). A server without the member was started before "plan" existed and closes the connection on it, so a caller does
  not send one and says to stop the device and start it again (a relaunch keeps the supervisor).
- `facts` is the version of the request's optional `"session"` member the server takes (1); a server without it closes the
  connection on that member. The member is what the core reads of this session's record as it sends the request:
  `{"id", "state", "t_up", "generation", "context", "run"}`, those the record has. The server judges it as it judges the
  record it asks the core for (`_session get`), and asks only when a request brings none or has waited more than 20 ms for its
  work slot. Only the core can send one: holding the channel is the authentication. The core reads the record anew for every
  request, so a fenced read's trailing ping sees a relaunch that began during the read.
  `looks` is the version of the two optional members of a `tree` or `look` the server takes (1); a server without it closes the
  connection on them. `wait_ms` is how long the caller waits, from the request's arrival: the observer ends the look well
  before that with what it has read. `reader` is the number of a caller that searches: when its last look was cut, this one goes
  on there and its reply has `ax_rest`.
  The member `"session"` counts toward the frame's limit: a caller whose request fits only without it sends it without, and the server asks.

## Version 2: the request-ID log (root ruling 17)

The core makes one durable write before it injects a tap: the intent R, with the `epoch` and `generation` it is sending to.
It makes one more durable write after the reply. After a crash of the core, the device log answers whether an intent with
no recorded outcome reached the device: never sent (safe to answer ServiceRestarting) or possibly injected
(OutcomeUnknown). No third fsync is needed.

### Identities

- **`rid`**: the caller's request ID for one effect. A string of 1 to 64 characters from `[A-Za-z0-9._:-]`. The core uses its
  intent ID.
- **`epoch`**: 32 lowercase hex characters, drawn at random each time a control server starts, and a new one each time
  `frostline relaunch` replaces the app alone.
  - The log lives in that server's memory only. A supervisor that execs back to Python and parks again starts a new epoch.
  - A relaunch that replaces only the app keeps the server, the frames directory and the generation. DisplayHost counts these
    swaps in `app-only.done` (`cycle`). At a count above 0 the epoch is the first 16 bytes of SHA-256 of
    `<the server's own epoch>/<count>`, and the log starts empty. A request meant for the replaced app is then refused
    `stale-epoch`, and nothing is sent.
  - The server reads the count at the start of each request and once more right before a mailbox publication. DisplayHost
    writes it once the new app runs, about 0.06 s after it took the request, so a request in between still carries the old epoch.
  - A caller learns the epoch from `ping`.
- **`generation`**: the device generation the server is pinned to, 1 + the number of `frames.g*` archives. A relaunch starts
  a new one.
  - The server opens `frames/` first, counts the archives after, and then checks that the path still names the
    directory it opened. A relaunch in between is refused (`unavailable`), so a generation number is never paired with
    another generation's mailbox.
  - The log is per (epoch, generation), and its generation **only moves forward**. A newer generation starts an empty
    log. An operation carrying an older generation than the log's is refused `stale-session` and changes nothing, so a
    delayed call can never reset the log back and reopen its IDs.

### `tap` in version 2

Params are the version-1 params plus `rid`, `epoch` and `generation`, all required. Before anything is sent, the server
refuses the tap in these cases:

| Condition | Error code | `data` |
| --- | --- | --- |
| `epoch` is not this server's | `stale-epoch` | `{"epoch": current}` |
| `generation` is not the log's (checked under the log's lock) | `stale-session` | `{"generation": current}` |
| `rid` is tombstoned | `tombstoned` | — |
| `rid` is already in the log | `duplicate` | `{"guest_receipt": evidence or null}` |
| the log already holds its maximum of IDs (see Bounds) | `busy` | — |

Otherwise the server enters R in the log, then expires the screen refs, then publishes the plan. **One rid publishes
at most one plan.** There is no retry, because the injector cannot prove that a failed plan sent no input. After
publication:

| Injector answer | Reply |
| --- | --- |
| `done` | `{"plan", "injector": "done"}` |
| any other status, no usable answer, a timeout, or cancellation | error `outcome-unknown` with `{"plan": n, "guest_status"?: status}` (the plan was published and may have injected) |

**Receipts are guest evidence.** The injector runs inside the app and writes its answer into the guest-writable mailbox.
So the log keeps that answer only as `guest_receipt`, which is never proof of delivery.

### `seen`

Params: `{"rid": R}`. Result: `{"state", "epoch", "generation", "guest_receipt"}`. `guest_receipt` is the injector's
answer as the guest wrote it, or null. It is evidence for diagnostics and never authority.

| state | meaning | the core's resolution |
| --- | --- | --- |
| `seen` | R arrived in this epoch and generation; its plan may have been published | OutcomeUnknown (never Delivered from `guest_receipt`) |
| `tombstoned` | R was tombstoned before it arrived | ServiceRestarting (it can never run) |
| `not_seen` | R never arrived in this epoch and generation (the log never forgets an ID) | send `tombstone(R, epoch, generation)`, then ServiceRestarting |

The core compares `epoch` and `generation` with its intent record:
- a different `epoch`: the server that might have seen R is gone, or has replaced its app and forgotten R, so OutcomeUnknown;
- a different `generation`: StaleSession;
- the device is unreachable: OutcomeUnknown.

The reference settlement is `ctrlSettle` in `ctrlridlog.go`; the core's recovery follows it. ServiceRestarting needs
`not_seen` and then a `tombstoned` answer for the same epoch and generation. A lost tombstone reply is OutcomeUnknown. No
answer settles Delivered. `TestNoDeviceAnswerSettlesDelivered` and `TestRecoverySettlementNeverClaimsNotSentForAnArrival`
hold this.

### `tombstone`

Params: `{"rid": R, "epoch": E, "generation": G}`: the epoch and generation the caller's intent was sent to. It is fenced
before anything is recorded:
- `epoch` is not this server's: refused `stale-epoch`, with `{"epoch": current}`.
- `generation` is not the log's, checked under the log's lock: refused `stale-session`, with `{"generation": current}`.

So a tombstone never lands in a replacement server or a later generation. Otherwise this is an atomic check-and-set under
the log's lock. Result: `{"state", "epoch", "generation", "guest_receipt"}`.

- R not in the log: R is recorded as tombstoned, and the state is `tombstoned`. From then on, a tap that carries R is refused
  `tombstoned`. This covers a request the dead core left in a socket buffer.
- R already arrived: nothing changes, and the state is `seen`.
- R already tombstoned: the state is `tombstoned` (idempotent).
- The tombstone set is full: `busy`, nothing recorded. The core answers OutcomeUnknown.

### Bounds

- **IDs.** The log never forgets an ID that arrived in its generation. It holds at most 65,536 IDs per generation. A full
  log refuses a new ID with `busy`, nothing sent; the core retries later or answers OutcomeUnknown. A relaunch (a new
  generation) or a new epoch starts empty.
- **Receipts.** Only the 4,096 newest finished arrivals keep their `guest_receipt`. Older ones keep their ID and lose the
  evidence.
- **Tombstones.** These are kept apart, at most 1,024 per generation, and are never evicted. A full set refuses
  `tombstone` with `busy`.
- **Memory.** At most about 65,536 × 100 bytes of IDs plus 4,096 receipts and 1,024 tombstones, roughly 8 MiB per server.

### What this does not cover

- **A server restart.** The log does not survive one. That is why `epoch` is part of the answer: `not_seen` is
  authoritative only for the epoch the intent was sent to.
- **Version-1 taps.** A tap without `rid` is not logged, and it keeps frostline_core's one retry on an abort. Only
  version-2 callers get at-most-once, dedupe and `seen`.

## Version 2 input methods

The following methods are v2-only. Existing version 1 and version 2 methods retain their shapes.
Every input method has the same required `rid`, `epoch` and `generation`
fields and admission outcomes as v2 tap. The v2 request-ID log covers every
input effect, including a single acknowledged key or caret repair. A parent
typing operation owns its child effect IDs so it cannot repeat an unknown send.

| Method | Additional params | Result |
| --- | --- | --- |
| `hid_plan` | `steps` integer 1..8192 | `{"plan": n, "injector": status}` |
| `type_secret` | `length` integer 1..65536 | `{"plan": n, "injector": status}` |
| `caret_end` | none | `{"moved": bool}` |

The control envelope remains strict JSON at 4 KiB. For `hid_plan` and
`type_secret`, the envelope is followed by exactly one binary body frame with a u32
big-endian payload length and exactly that many bytes. The body cap is 256 KiB.
The 5 s per-frame idle deadline and the same SCM_CREDENTIALS and live pidfd checks apply. A body byte from another process closes the connection before the rid is entered. For `hid_plan`, the payload is the existing
fixed-width injector steps without the plan header. The expected length is the
declared step count times the existing step width. The server accepts only
key down/up and single-finger touch down/move/up. It validates opcodes, reserved
fields, finite display coordinates and delay bounds before writing a plan. The
initial touch must be inside the display, with the same point, scale and 3×
pixel-coordinate hint as tap. A swipe may end outside the display as in the
existing swipe command. Summed step delays must be at most 60,008 app ms, including the final 8 ms sample interval of the longest legacy swipe. A nominal 60,000 ms swipe with 7,500 move steps has 7,501
nonzero 8 ms delays and one zero-delay up step, for 60,008 app ms and 7,502
steps. The server preserves those bytes. A plan beyond the duration limit
returns `usage` before writing anything. The wall budget is the scaled sum plus 25 s for locks and the injector wait.
The admission ceiling is 600 s for the legacy scaled duration plus injector wait. If the scaled summed delays plus
10 s exceed 600 s, return `usage` before writing anything. The message asks
the caller to lower the time scale or split the gesture. This deliberately
replaces legacy's roughly 60,010 s wall allowance at scale 1000.
Other methods retain the 25 s budget.
A long plan interrupted by the 3 s shutdown drain resolves as OutcomeUnknown. For `type_secret`, the payload is typed stdin.
The header length must equal `length`. The server validates UTF-8, the usable
HID layout and the resulting step count before admission. These bytes never
become command arguments, environment, observer requests, diagnostics or
receipt data. The only disk representation is the sensitive injector plan.
Remove it after the injector result or at terminal cleanup, including on refusal.
The request-ID log keeps only the existing bounded guest receipt evidence. It stores no stdin bytes or length. An incomplete or malformed binary frame closes the connection
with no effect. The declared and actual lengths must match before allocation.
The server enters the rid only after the whole body is read and validated. Neither binary payload is split into independently executable
requests.

The fenced write and observer call consume a device work slot and the call
budget. Before publication, valid payloads that cannot be executed report `usage`, `busy`,
`timeout`, `unavailable`, `no-session`, `device-failed` or `internal` as
appropriate, in addition to the shared v2 request-ID errors. After publication, any plan result other than
`done` and any missing, malformed, cancelled or timed out observer response is `outcome-unknown`,
including interruption during the 3 s drain. A plan error carries `plan` and optional `guest_status`.
Each rid publishes at most one plan or observer command. The server never retries an effect. Secret failures
return constant messages. `caret_end` uses the observer's single-line LTR
caret operation and takes a work slot. Its direct response contains only the validated boolean
`moved`. For duplicate or lookup, the optional guest receipt can carry only that bit for a completed caret call.
The bit is guest-reported evidence only. Recovery treats a seen rid as OutcomeUnknown regardless of the guest receipt.

These methods must ship in the first kit containing v2. If an earlier v2 server ships first, introduce the methods in v3.

## Version 2 `frame.capture`: a fresh screenshot with a host capture receipt

`frame.capture` returns the device's current screen: one frame DisplayHost renders for this request, never older pixels.
It also returns a receipt the host wrote. It is v2-only. It takes a work slot and the 25 s call budget, and it is not
an effect: no `rid`, no request-ID log entry.

**Request.** Params, all required:
- `epoch`: the server's epoch, as from `ping`;
- `generation`: the device generation the caller means;
- `timeout_ms`: 1..5000, how long to wait for DisplayHost's answer.

One param is optional: `held`, only ever `true`, never together with `native`. The caller says that the host holds the
device clock still (`frame freeze`, a paused take). DisplayHost renders at a step only, so a request would wait for a
step nobody is sending, and the screen cannot change without one. Nothing is requested: step 1 below reads `served`, and
both `request` and `served` of the receipt are that value. The copy and its bracket are the same.

**Refusals before anything is requested.**

| Condition | Error code | `data` |
| --- | --- | --- |
| `epoch` is not this server's | `stale-epoch` | `{"epoch": current}` |
| `generation` is not the pinned one | `stale-session` | `{"generation": current}` |
| a relaunch is in progress | `unavailable` | — |
| no work slot | `busy` | — |

**Freshness.** These are render-on-demand's request-number semantics (#1261, `frostline_demand.fresh_frame`), on the
pinned frames directory:
1. Read the activity record (`display.present` + 192, seq-checked: an odd or changing seq is re-read, at most 4 tries).
   A request is only ever made from a coherent read. A torn record is read again (2 ms steps, at most 250 ms). If it
   never reads coherently, the call is `unavailable` and nothing is requested. A guest could otherwise hide an older
   answer that would then count as the reply.
2. Add 1 to `want` in `display.demand` under its lock, waiting at most 250 ms for the lock. A short, torn or foreign
   page is rewritten from the record's `served`, and the new `want` is strictly after `served`. A missing page is
   created. The request number is the new `want`: R.
3. Wait for the activity record's `served` to reach R, compared on the 64-bit ring. Every 200 ms, rewrite the page
   unchanged to wake DisplayHost, recreating it if it is gone.
4. Only an answer to R counts. Every file under `frames/` is guest-writable, so nothing in them can switch the request
   off or vouch for older pixels.

**Freshness failures.** Each of these returns nothing: no pixels, no fd.

| Condition | Error code |
| --- | --- |
| the page cannot be written | `unavailable` |
| no activity record within 250 ms | `not-found`, with `{"why": "no-activity-record"}` |
| R not served within `timeout_ms` | `timeout` |

**Copy.**
- `display.rgba` is opened `O_NOFOLLOW | O_NONBLOCK` through the pinned directory and must be a regular file of exactly
  `screen_w × screen_h × 4` bytes. That is RGBA8, portrait, in display points, from the record the server was started
  with; it is bounded at 64 MiB.
- It is copied into a new memfd, which is then sealed: `F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE | F_SEAL_SEAL`.
- The copy is bracketed by DisplayHost's framebuffer seqlock: FLPR at `display.present` + 0 (u32 magic `FLPR`, u32
  version 1, u64 seq). Every copy into `display.rgba`, whether for a request, a lease or a free-running raster, makes seq
  odd before it and even after it.
  - seq must be even before the copy: waited for in 2 ms steps, at most 250 ms. No present record at all is
    `device-failed` `{"why": "no-present-record"}`.
  - After the copy: the very same seq, `served` still at or after R, and the pinned directory still the live one.
  - Otherwise the copy is taken once more, and a second overlapped copy is `device-failed` `{"why": "torn"}`.
- The file itself must not change while it is read: no byte past the expected size, and the same size, mtime, ctime,
  owner and link count after the copy as before. Otherwise the call is `device-failed` `{"why": "changed"}`. A frame
  file that is not a single-link regular file of the service user is `device-failed` `{"why": "frame-file"}`.
- Wrong size, not a regular file, or unreadable: `device-failed`.

**Reply.**

```
{"width": W, "height": H, "format": "rgba8", "bytes": W*H*4,
 "receipt": {"kind": "frostline.capture/1", "device": SID, "session": KEY, "epoch": E, "generation": G,
             "request": R, "served": S, "host_unix_ns": N, "host_mono_ns": M, "sha256": HEX[, "render_media": T]}}
```

`render_media` (presented lane only, optional) is when DisplayHost rendered the copied frame, in seconds of the host's
CLOCK_MONOTONIC (FLS1's media clock). It is read from the present record (FLPR, `display.present` + 32) inside the same
seq bracket as the copy, so it is that frame's own. The record is guest-written, so this is a guest report, not a host
fact: it is sent only as a finite number in (0, 3.2e9) and left out otherwise. A live view uses it to draw its scene at
the picture's moment.

The reply frame carries exactly one descriptor, sent with `SCM_RIGHTS` on its first byte: the sealed memfd holding the
`bytes` pixels, at file offset 0.
- A caller that does not take the descriptor (a v1 client) is never sent one: this method is v2-only.
- The caller must check that the descriptor is a sealed memfd of exactly `bytes` bytes, and that its sha256 is the
  receipt's.

**What the receipt vouches for.** The host wrote the receipt, and its fields are host facts:
- this server (`epoch`) for this session (`device`, `session`) and generation asked DisplayHost for request R;
- it read an activity record answering at or after R (`served`);
- it then copied the bytes whose SHA-256 is `sha256`, at host time `host_unix_ns` (CLOCK_REALTIME) and `host_mono_ns`
  (CLOCK_MONOTONIC).

It does **not** vouch for the pixels. DisplayHost runs with the device, and `display.rgba` is guest-writable, so the
content is guest-produced evidence (`guest.Validated[...]` after the caller's format checks). The receipt is custody, not
authenticity. A recovery or authorization decision never takes the pixels as authority.

### `frame.capture` with `native`: DisplayHost's native render lane

The params may add `"native": {"scale": S}`, with S being 0, 1, 2 or 3. 0 means the scale the app sees; this is legacy
`native_frame(scale=0)`. It is the render lane behind `screenshot --native`, `--scale` and `look --zoom`. Without
`native` the method is unchanged: the presented frame.

**Freshness.** Freshness is keyed to a host nonce, never to filesystem state:
1. One native capture runs at a time per device (a `native.lock` held from the request to the cleanup). DisplayHost
   polls a single request name, so a second request would replace the first.
2. The server draws a nonce N: 53 random bits (exact as a JSON number), never 0, and never one this server has issued
   before in its epoch. At most 65,536 per epoch; beyond that, `busy`.
3. It writes `frostline-native-shot.req` (`N S\n`) into the pinned frames directory, by a private temporary file and
   rename.
4. It waits for `frostline-native-shot-N.json`. Only the answer named for N counts; files for any other N are ignored.
5. The `timeout_ms` param bounds the wait (up to 5000, within the call budget). Legacy waited up to 30 s; a native
   render that needs longer fails here with `timeout`.

**The answer.**
- The `.json` is a guest file (CTRL-SPEC "Guest files"), at most 4 KiB, a strict JSON object.
- Only its absence keeps the call waiting. If it is there but malformed, linked, oversized or not a regular file, the
  call fails at once with `device-failed` `{"why": "native-answer"}`, never a timeout.
- `ok` must be true. Otherwise the call is `device-failed` `{"why": "native-error"}`, and the answer's error text is
  never echoed.
- `w` and `h` must each be a JSON number that is a whole number from 1 upward. A missing value, null, a string, a bool,
  a fraction or a negative never counts as one.
- They must fit the **requested** scale: `w ≤ points_w × S` and `h ≤ points_h × S`, or the same with the sides swapped
  for a rotated scene. S = 0 means the app's scale, which the host record carries as `app_scale`. `w × h × 4` must be at
  most 64 MiB. Otherwise the call is `device-failed` `{"why": "native-size"}`.
- `frostline-native-shot-N.bgra` follows the guest-file rules and must be exactly `w × h × 4` bytes.

**Copy and cleanup.**
- The `.bgra` is copied as-is into a sealed, rewound memfd. The format is `"bgra8"`; the host does no channel swap.
- As for every copy, the file must not change while it is read: no byte past its size, and the same size, mtime, ctime,
  owner and link count after.
- The pinned directory must still be the live one after the copy. Otherwise the call is `unavailable`.
- Under the lock, the request's `.req` (if it is still ours), `.json` and `.bgra` are removed afterwards, success or
  not.

**Reply.** As for the presented frame, except:
- `format` is `"bgra8"`;
- the receipt adds `"lane": "native"` and `"scale": S`;
- `request` is the nonce N, and `served` is N.

The presented lane's receipt gains `"lane": "presented"` and `"scale": 0`.

**Errors.**
- The epoch and generation fence and the work slot are as for the presented lane.
- No answer within `timeout_ms`: `timeout`. Nothing older is ever returned.
- A malformed answer, a wrong size, or a non-regular file: `device-failed`.

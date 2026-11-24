# Device control protocol (ctrl socket)

This protocol runs between a native caller of the service user and the parked Go supervisor of one device session. Callers are the
CLI and the core's tap path. The server is `ctrlserver.go`, `ctrlproto.go` and `ctrldispatch.go`; the Python client is
`frostline_ctrl_sock.py`. This file is the contract. Version 2 (the request-ID log, root ruling 17) is specified here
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
  - Every thread of the peer has NoNewPrivs 0: a native process, never a device or extension sandbox. Each of these
    refuses the peer:
    - the task list cannot be read whole, or holds 4,096 threads or more;
    - a thread's status cannot be read, or its NoNewPrivs line is missing or cut off;
    - the task list differs between the enumeration before the status reads and the one after.
  - The peer is not in a device app's cgroup (`ios-linux-app-*`), and its cgroup can be read.
  - The peer's pidfd is still live after those checks.
  - **Every frame is the peer's.** The listener sets `SO_PASSCRED`, so each read carries its writer's credentials. A
    frame written by any process other than the accepted peer (a connection handed to a child, say) closes the
    connection, as does a frame read after the peer's pidfd reports it exited.

  A refused peer gets a close and reserves nothing. The client also checks the server: same uid, the supervisor pid
  recorded in the session, and native.
- **Framing.** Each frame is a u32 big-endian length followed by one strict JSON value:
  - duplicate keys, NaN and Infinity, lone surrogates and trailing data are refused;
  - a request is at most 4 KiB, a reply at most 8 MiB;
  - the length is checked before the body is read;
  - a malformed frame closes the connection, with no reply;
  - request ids strictly increase per connection: a repeated or smaller id closes it.
- **Limits.**
  - Connections: 8 per server, at most 5 per peer process.
  - Work: 2 observer or tap calls in flight per device. Further calls wait up to 3 s, then get `busy` with nothing sent.
    The wait also ends when the server stops (`no-session`, nothing sent).
  - Each call has one 25 s budget from its arrival. It covers the wait for a work slot, every lock wait and every mailbox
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

## Messages (version 1)

Request: `{"jsonrpc":"2.0","id":N,"method":M,"params":{...}}`, optionally with `"v":V`. N is an integer from 1 to 2^53-1,
unique per connection. Each request gets exactly one reply: `{"jsonrpc":"2.0","id":N,"result":{...}}` or
`{"jsonrpc":"2.0","id":N,"error":{"code":C,"message":S,"data":{...}}}`.

| method | params (exactly these) | result |
| --- | --- | --- |
| `ping` | `{}` | `{"session": key}` |
| `tree`, `look` | `all_nodes` bool, `hit` bool | the observer's reply: `status` string (≤ 64 chars) and optional `nodes` (≤ 50,000 objects) |
| `tap` | `x`, `y` finite numbers in [-4096, 4096]; `hold_ms` integer 0..10000 | `{"plan": n, "injector": status}` |
| `present_wait` | `after` uint64; `timeout_ms` 1..1000 | `{"count": n}` once the activity count differs from `after`, or `{"count": null}` on timeout |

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
  replies `{"session", "v", "epoch", "generation"}`.

## Version 2: the request-ID log (root ruling 17)

The core makes one durable write before it injects a tap: the intent R, with the `epoch` and `generation` it is sending to.
It makes one more durable write after the reply. After a crash of the core, the device log answers whether an intent with
no recorded outcome reached the device: never sent (safe to answer ServiceRestarting) or possibly injected
(OutcomeUnknown). No third fsync is needed.

### Identities

- **`rid`**: the caller's request ID for one effect. A string of 1 to 64 characters from `[A-Za-z0-9._:-]`. The core uses its
  intent ID.
- **`epoch`**: 32 lowercase hex characters, drawn at random each time a control server starts.
  - The log lives in that server's memory only. A supervisor that execs back to Python and parks again starts a new epoch.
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
- a different `epoch`: the server that might have seen R is gone, so OutcomeUnknown;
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

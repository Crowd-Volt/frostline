# Device control protocol (ctrl socket)

This protocol runs between a native caller of the service user and the parked Go supervisor of one device session. Callers are the
CLI and the core's tap path. The server is `ctrlserver.go`, `ctrlproto.go` and `ctrldispatch.go`; the Python client is
`frostline_ctrl_sock.py`. This file is the contract. Version 2 (the request-ID log, root ruling 17) is specified here
before it is built, so the core side (W2-tap) can code to it.

## Transport

- **Endpoint.** `STATE/control-socket/<sha256(key)[:24]>.sock`. The socket has mode 0600 and sits in a 0700 directory
  owned by the service user. `key` is `[session id, boot id, t_up, supervisor pid]` as compact JSON (`_control_session_key`).
  Callers address the socket through `/proc/self/fd/<dirfd>/<name>`, and no path component is followed as a symlink.
- **Peers.** The server admits a connection only when all three hold:
  - the peer has the service user's uid;
  - every thread of the peer has NoNewPrivs 0 (a native process, never a device or extension sandbox);
  - the peer's pidfd is still live after those checks.

  A refused peer gets a close and reserves nothing. The client also checks the server: same uid, the supervisor pid
  recorded in the session, and native.
- **Framing.** Each frame is a u32 big-endian length followed by one strict JSON value:
  - duplicate keys, NaN and Infinity, lone surrogates and trailing data are refused;
  - a request is at most 4 KiB, a reply at most 8 MiB;
  - the length is checked before the body is read;
  - a malformed frame closes the connection, with no reply.
- **Limits.**
  - Connections: 8 per server, at most 5 per peer process.
  - Work: 2 observer or tap calls in flight per device. Further calls wait up to 3 s, then get `busy` with nothing sent.
  - Each call has one 25 s budget that covers every lock wait and mailbox step.
  - Idle: 5 s per frame.
  - Shutdown cancels calls in flight and drains them (at most 3 s) before the endpoint is removed.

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
`internal`.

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
It makes one more durable write after the reply: the receipt and the outcome. After a crash of the core, the device log
answers whether an intent with no recorded outcome reached the device. No third fsync is needed.

### Identities

- **`rid`**: the caller's request ID for one effect. A string of 1 to 64 characters from `[A-Za-z0-9._:-]`. The core uses its
  intent ID.
- **`epoch`**: 32 lowercase hex characters, drawn at random each time a control server starts.
  - The log lives in that server's memory only. A supervisor that execs back to Python and parks again starts a new epoch.
  - A caller learns the epoch from `ping`.
- **`generation`**: the device generation the server is pinned to, 1 + the number of `frames.g*` archives. A relaunch starts
  a new one.
  - The log is per (epoch, generation). Entries of an earlier generation are discarded when the server pins a new one.

### `tap` in version 2

Params are the version-1 params plus `rid`, `epoch` and `generation`, all required. Before anything is sent, the server
refuses the tap in these cases:

| Condition | Error code | `data` |
| --- | --- | --- |
| `epoch` is not this server's | `stale-epoch` | `{"epoch": current}` |
| `generation` is not the one pinned now | `stale-session` | `{"generation": current}` |
| `rid` is tombstoned | `tombstoned` | — |
| `rid` is already in the log | `duplicate` | `{"receipt": receipt or null}` |
| the log cannot take an entry (see Bounds) | `busy` | — |

Otherwise the server enters R in the log as `in_flight` before it writes the input plan. That entry is the device's
record that R arrived. When the injector answers, the server stores the result as R's receipt (`{"plan", "injector"}`).
A tap that ends without an injector answer (timeout, cancel, `device-failed`) keeps its entry with receipt `null`, since
the plan may have been written.

### `seen`

Params: `{"rid": R}`. Result: `{"state", "epoch", "generation", "receipt"}`. `receipt` is non-null only when `state` is
`seen` and the injector answered.

| state | meaning | the core's resolution (ruling 17) |
| --- | --- | --- |
| `seen` | R arrived in this epoch and generation, and a plan may have been written | receipt present: Delivered. Receipt null: OutcomeUnknown |
| `tombstoned` | R was tombstoned before it arrived | ServiceRestarting (it can never run) |
| `not_seen` | authoritative: R never arrived in this epoch and generation, and the log has evicted nothing in this generation | send `tombstone(R, epoch, generation)`, then ServiceRestarting |
| `unknown` | R is not in the log, but the log has evicted entries in this generation, so absence proves nothing | OutcomeUnknown |

The core compares `epoch` and `generation` with its intent record:
- a different `epoch`: the server that might have seen R is gone, so OutcomeUnknown;
- a different `generation`: StaleSession;
- the device is unreachable: OutcomeUnknown.

### `tombstone`

Params: `{"rid": R, "epoch": E, "generation": G}`: the epoch and generation the caller's intent was sent to. Like a tap,
it is fenced before anything is recorded:
- `epoch` is not this server's: refused `stale-epoch`, with `{"epoch": current}`.
- `generation` is not the one pinned now: refused `stale-session`, with `{"generation": current}`.

A tombstone therefore never lands in a replacement server or a later generation, where the same ID could be a valid new
request. Otherwise this is an atomic check-and-set under the same lock as a tap's log entry. Result:
`{"state", "epoch", "generation", "receipt"}`.

- R not in the log: R is recorded as tombstoned, and the state is `tombstoned`. From then on, a tap that carries R is refused
  `tombstoned`. This covers a request the dead core left in a socket buffer.
- R already arrived: nothing changes, and the state is `seen`, with the receipt if one exists. The core then resolves from the
  receipt as for `seen`.
- R already tombstoned: the state is `tombstoned` (idempotent).
- The tombstone set is full: `busy`, nothing recorded. The core answers OutcomeUnknown.

### Bounds

- **Arrivals.** The log keeps at most 4096 arrival entries per generation. When it is full, the oldest entry whose tap has
  ended is evicted, and the generation is marked `evicted`. From then on, `seen` answers `unknown` for any rid not in the
  log. If every entry is still in flight, a new tap is refused `busy`.
- **Tombstones.** These are kept apart, at most 1024 per generation, and are never evicted. A full set refuses `tombstone`
  with `busy`.
- **Memory.** About (4096 + 1024) × (64 + a receipt of ≤ 100 bytes) ≈ 1 MiB per server at worst.

### What this does not cover

- **A server restart.** The log does not survive one. That is why `epoch` is part of the answer: `not_seen` is
  authoritative only for the epoch the intent was sent to.
- **Version-1 taps.** A tap without `rid` is not logged. Only version-2 callers get dedupe and `seen`.

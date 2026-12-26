# Frostline wire protocol, version 1

The front (`frostline`) talks to the box service (`frostline-core serve`) over `/run/frostline/core.sock`, a unix stream
socket. Remote contexts carry the same frames as the body of an HTTP/2 `POST /v2/call` (wave 3). This package is the only
encoder and decoder.

## Framing

Each frame is a big-endian `u32` length followed by that many bytes of JSON: the framing of the retired Python
`frostline_ctrl_sock.py`, unchanged.

- The length is checked before the body is read or allocated: `0 < length ≤ cap`. The cap is **64 KiB** for the
  client's first frame (the call) and **1 MiB** for every other frame in both directions.
- The payload is one JSON object, strictly decoded:
  - valid UTF-8 and RFC 8259 grammar, so `NaN`, `Infinity`, single quotes and trailing commas are refused;
  - no duplicate member names in any object, comparing decoded names (`"a"` and `"a"` are the same name);
  - no lone surrogate escapes (Python accepts them; Go would silently rewrite them, so the wire refuses them);
  - no float that overflows a double (`1e400`), nesting at most 32, and nothing after the value except JSON whitespace;
  - members match the frame's table exactly: every required member present, no other member, no `null` member, and
    names compared byte for byte (encoding/json alone would match `"Verb"` to `verb`);
  - every member's JSON type is checked on the raw value before Go decodes it: strings, integer literals (no fraction or
    exponent), booleans, objects, objects of strings (`env`), and `b64` as a padded standard base64 string spelled
    without escapes;
  - an optional member, when present, carries a value its omission does not mean: a non-empty `device` or `session`, a positive
    `deadline_ms`, `run_owner_only`, `pinned` and `solo` only as `true`, a non-empty error `phase` or `effect`.
- Encoding is compact, ASCII only (`\uXXXX` escapes outside `' '..'~'`, as Python's `json.dumps(ensure_ascii=True)`),
  with no HTML escaping. Empty byte chunks encode as `""`, never `null`. The encoder decodes its own output with the
  receiver's rules before returning it, so a frame the receiver would refuse (raw members included) is never sent.
- Byte members (`b64`) are standard base64 with padding. A byte chunk is at most 512 KiB before encoding.
- A refusal of any of these rules closes the connection. Nothing is answered on a malformed frame.

`testdata/ctrl_sock_vectors.json` holds frames that the Python ctrl_sock codec wrote or judged
(`testdata/gen_ctrl_vectors.py`). The Go codec agrees with every one, except lone surrogates (above).

## Connection

One call per connection. The client sends `call` first, then any of `stdin`, `stdin_eof` and `cancel`. The server sends
`accepted`, then `out`, `err`, `event` and `artifact` frames in any order, and ends with exactly one `exit`, then closes.
Closing the connection is a cancel. Concurrency is several connections.

Peer authentication happens before the server reads the first byte (design §3). The server installs an absolute
admission deadline before its first read (`NewServerConn` requires one): a peer that sends nothing, or part of a frame,
loses the connection then. A failed `Recv` closes the connection. The service bounds how many connections may be in
admission at once. A transport timeout keeps its identity (`errors.Is(err, os.ErrDeadlineExceeded)`) beside
`ErrProtocol`. A refused peer receives one `exit` with
code 125 and a `denied` error, and the connection closes.

## Frames

Every frame is an object with a string member `t`. The tables list the other members. `?` marks an optional member.

### Client → server

| `t` | Members | Rules |
| --- | --- | --- |
| `call` | `v`, `id`, `verb`, `args`, `device?`, `deadline_ms?`, `reply`, `output`, `tty`, `env`, `cwd`, `fds` | first frame only; descriptors attached, one per `fds` entry, in order |
| `origin` | string, optional | `cli`, `serve`, `code_mode`, `mcp`, `ssh_forced`, `journal`, `gated`, or `extension`. The declaration only restricts authority. |
| `stdin` | `b64` | ≤ 512 KiB |
| `stdin_eof` | | |
| `cancel` | `reason` | ≤ 256 bytes |

`call` members:

| Member | Type | Rule |
| --- | --- | --- |
| `v` | int | `1` (a server accepts N and N−1 for one release) |
| `id` | string | `[A-Za-z0-9_-]{1,64}`, chosen by the client; receipts are looked up by it (Go type `CallID`) |
| `verb` | string | `[a-z_][a-z0-9_-]{0,39}`, or two such words with one space for a path verb (`state clear`, `device rotate`); the service refuses a verb outside the public schema, internal names included |
| `args` | object | typed per verb by the generated schema; the wire checks only that it is a strict object |
| `device` | string | `[A-Za-z0-9][A-Za-z0-9._-]{0,63}` |
| `deadline_ms` | int | `1..86400000`; absent means the verb's `guard.default_deadline_s` |
| `flow_env` | object of strings | optional for `flow` only. The front reads private caller files, merges values in file order (last wins), and sends the resulting map separately from process environment and argv. Explicit `-e` values keep precedence. Send a nonempty object with at most 128 entries and 32 KiB encoded. Keys use shell variable name syntax and contain at most 128 characters and values exclude NUL and Python line separators. |
| `launch_secrets` | object of strings | optional for `up` only. Contains values resolved from the caller’s secret source by reference name. Send a nonempty object with at most 128 entries, 128 bytes per key, 4096 bytes per value and 32 KiB encoded. Keys and values exclude NUL. |
| `run_owner_only` | `true` | optional; marks a call a script or an agent makes (Code Mode, MCP): the service hides what has no owner (`ps` leftovers) and the Python steps answer as a run's. Which devices a Code Mode call reaches is decided by `origin` and `session`. It only removes authority, so the service honours it from any caller |
| `pinned` | `true` | optional; marks a call made through a token pinned to a device (`frostline serve`): `device` is then that device, and `state restore`, `state rm` and `state save --replace` reach only a snapshot whose receipt records that device (`forked_from`), `state list` lists only those, and `up --from` starts only from one of those: the service refuses any other value, a device's name or a name no snapshot has included, before the launch. The serve transport sets it from the token on every call it relays, whatever the client sent; the front sets it on the calls of a pinned token's MCP session and on the inner calls of that session's runs (`FROSTLINE_PINNED`). It only removes authority, so the service honours it from any caller |
| `session` | string | optional; `[0-9A-Za-z][0-9A-Za-z-]{0,13}`, the agent session the call comes from (`FROSTLINE_SESSION`, set by the front). An agent's call (`run_owner_only`) is refused on a device another agent session owns: its `a-ID`, the device its session record names or its connection named, or a device its runs started (the record's `devices`, written by `up` before the launch), and on any argument whose catalog `reach` names one (`service/custody.go`). **Not isolation:** the session and the markers come from the caller's environment, so this confines an agent limited to MCP `execute`; a shell-capable agent of the same account can claim any session (the tenancy model isolates accounts) |
| `device_key` | string | optional; 32 to 256 plain characters without a space, the key of the private devices the caller may reach (`frostline up --private FILE`). The front reads it from the file `--private` or `FROSTLINE_DEVICE_KEY` names, which must be the caller's own with mode 0600; the call's arguments and environment carry the file's name at most. A call that names a private device in `device` or in any argument whose catalog `reach` names one is refused without its key, whatever its origin (`refused_by: "private"`, `service/custody.go`, which lists the few verbs that need none). The service keeps a SHA-256 of the key and puts neither in a reply, a log or a run's record. **Not isolation:** it keeps the account's other pages, scripts and mistakes out; a program of the same account can read the file |
| `solo` | `true` | optional; names the box's single session (the global `--solo`) instead of a device. It excludes `device`; the service decides which verbs accept it |
| `reply` | `"text"` \| `"typed"` | text: rendered stdout and stderr bytes (CLI); typed: `exit.result` (MCP, Code Mode) |
| `output` | `"json"` \| `"human"` | |
| `tty` | `{stdout: bool, stderr: bool, cols: int 0..1000}` | |
| `env` | object of string → string | ≤ 64 entries, keys `[A-Z_][A-Z0-9_]{0,63}`, values ≤ 4096 bytes without NUL; the service refuses any key outside `env_keep.json` |
| `cwd` | string | absolute, ≤ 4096 bytes, no NUL; display only |
| `fds` | array of `{name, kind}` | ≤ 16; `name` `[a-z][a-z0-9_-]{0,31}`, unique; `kind` `in-file` \| `in-dir` \| `env-file` |

There is **no identity member**. Identity is the kernel's peer credential. A `user`, `uid` or any other unknown member is a
protocol refusal.

### Server → client

| `t` | Members | Rules |
| --- | --- | --- |
| `accepted` | `call` | the service's call id, same pattern as `id` |
| `out` | `b64` | stdout bytes, copied verbatim by the front |
| `err` | `b64` | stderr bytes |
| `event` | `kind`, `data?` | `kind` `[a-z][a-z0-9_.-]{0,31}`; `data` an object (progress for `up`, `wait`; MCP and Code Mode streams). `record.take` `{instance}` names the recording the box keeps for a foreground `record` until the front calls `record DIR --received INSTANCE`. A front skips a kind it does not know |
| `artifact` | `name`, `kind`, `size`, `mode`, `out?` | one descriptor attached (local); `name` one path component; `kind` `out-file` \| `out-dir` (tar stream); `mode` permission bits only (≤ `0o777`); `out` (a remote call's output over 4 MiB, `size` > 4 MiB): the lower-case hex sha256 of the blob the core parked in the caller's blob store, and then no descriptor is attached; the front fetches it with `GET /v2/out/<sha>` after the call, as the same token that was sent the frame (another token of the member, an uploaded input or an expired announcement is refused `scope`); the blob stays pinned while the call runs and for an hour after it ends. A token may name a blob as an input slot, or see it `committed` on HEAD, only if it uploaded it (an upload of bytes serve already holds for another token is hashed and discarded, not deduplicated) or was announced it; any other blob is `blob_missing` to that token |
| `chunk` | `b64` | HTTPS only: the artifact body |
| `exit` | `code`, `result?`, `error?`, `timing` | last frame; `code` 0..255 is the front's exit status; `timing` `{dispatch_ns, device_ns}` |

`exit.error` is `{code, message, phase?, effect?, data?}`:

- `code` is one of `usage`, `denied`, `stale_session`, `busy`, `deadline`, `evidence_unavailable`, `device_failure`,
  `outcome_unknown` or `service_restarting`.
- `message` is at most 64 KiB, `phase` matches `[a-z][a-z0-9_]{0,31}`, and `data` is an object.
- `effect` is `none` (nothing was sent), `unknown` (it may have been, so look up the receipt and never replay) or
  `applied`.

## Descriptors (`SCM_RIGHTS`)

- Descriptors travel in the same `sendmsg` as the first byte of their frame. The receiver reads that byte alone, and a
  descriptor that arrives with any later byte of the frame fails the frame. A `call` carries exactly `len(fds)`
  descriptors, and an `artifact` carries exactly one (none when it names a parked blob in `out`). Any other frame carries none.
- A receiver refuses the following and closes every descriptor that arrived with the frame: a count mismatch, more than
  16 descriptors, a truncated control message (`MSG_CTRUNC`), or a control message other than `SCM_RIGHTS`.
- Received descriptors are close-on-exec.
- The service checks each input with `CheckFD`. The descriptor must be read-only (never `O_PATH`, never writable) and a
  regular file for every kind. An `in-dir` is a regular tar file. A pipe, socket, device or directory is refused, because
  reading one could wait forever or never end.
- The type check does not freeze the contents. The service reads an input only through `Quarantine`. It makes one
  bounded copy into a private file, reads at offsets, and refuses the input if its size or modification time changed
  during the copy. Validation and extraction use only the copy.
- The core never writes to a caller's descriptor or path. Outputs come back as `artifact` frames, and the front writes
  them as the caller. Deferred recording returns a read-only pipe with exactly the advertised archive size. The caller
  consumes the stream before waiting for the call exit.

## Cancellation and deadlines

A `cancel` frame or a closed connection cancels the call. Before injection, the call aborts cleanly with exit 130. After
injection, the journal decides, and the call can end `outcome_unknown`. A cancel is never a replay.

## Admission commit (the service's contract)

The service checks a call's identity and authority at four points:

1. **Connect.** It reads the connector's kernel credentials and runs the admission table before reading the first byte.
2. **Submission.** The process that wrote the call frame must pass admission as the same principal. Its identity comes
   from the kernel's `SCM_CREDENTIALS` and `SCM_PIDFD` on the frame. Every later frame must come from that same process:
   the same pidfd inode, still alive.
3. **Dispatch.** The check from point 2 runs again when the call leaves its device queue.
4. **Commit.** The handler runs the full check once more immediately before the call's first external effect. For the
   legacy adapter, that is just before it starts the CLI. The check re-reads the sender's real and effective uid and gid,
   the NoNewPrivs flag of every thread (the thread list is read before and after the per-thread check, and a list that
   keeps changing is refused), the mount namespace, the cgroup, and the live group membership. It also re-reads the
   caller policy file and runs authorization again against the host facts as they are now. If any of these fails,
   nothing starts.

**Residual gap.** The commit check is the last one. A sender that changes state after it (sandboxes itself, execs,
exits) keeps the call it has already committed. Its later frames are still refused if they come from another process.
A process whose threads share one file table with a sandboxed thread is one trust domain to the kernel's process-level
credentials. The per-thread NoNewPrivs check refuses such a process while the sandboxed thread exists at a check.

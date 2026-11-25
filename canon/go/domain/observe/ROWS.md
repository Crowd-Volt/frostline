# Screen ref file

`RUN/rows.json` is host-owned. The legacy solo layout without a run keeps its frame at `STATE/frostline-agent[/devices/D]/rows-ID.json` in Python; Go does not read or write it (see below). Publish a complete JSON object by replacing the file atomically in its own directory. The host session record selects the file. A ref may not supply a path.

## One path rule

`hostfacts.refFrameDir` is the only place that derives the location, and every reader and writer goes through it:

- With a `run` in the host session record, the file is `RUN/rows.json`. `RUN` must be absolute and clean and sit directly under `STATE/runs`. The directory name does not have to equal the session ID. A run elsewhere, a symlinked run directory and a nested path are refused.
- With no run, Go refuses (`ErrRefLocation`). Python's solo frame is `STATE/frostline-agent[/devices/D]/rows-ID.json`, which the host record alone cannot name, and no ready session has one. `ExpireRefFrame` with generation 0 is still a no-op for such a record, as Python's `expire_rows` is.
- Every directory opened on the way is owned by the host user and not writable by group or others. The frame itself must be a lone regular file (one link) with the same owner and mode.

Lab mode, where the legacy `RUNS` directory is not `STATE/runs`, fails closed in Go and keeps working in Python.

## Shared operations (`adapters/hostfacts`)

| Function | Does |
| --- | --- |
| `LockRefInput(ctx, session, device)` | Takes the device `input.lock`. Held by the publisher from the generation read to the write, and by the invalidator. |
| `ReadRefFrame(session)` | Strict, bounded decode: no unknown fields, no duplicate keys, at most 200 rows, a generation from 1 to 2^53-2, and `MaxRefFrameBytes` (1 MiB) for every reader and writer. A missing frame wraps `os.ErrNotExist`. It does not lock, because writers replace the file whole. |
| `ExpireRefFrame(ctx, session, device, generation)` | Under the lock, sets `active` to false and keeps the generation counter, scope, rows and any other field. Returns the frame as it was. With a non-zero `generation` the frame must be active at exactly that generation (`ErrRefFrameStale`). With zero, a missing or inactive frame is already expired. A session with no run has nothing to expire. |
| `PublishRefRows` | Under the lock: reads the generation, projects rows, rechecks the host and resident identities, authorizes, then replaces the frame. |

A frame with an unreadable or missing generation starts a new random counter (a random 48-bit value plus one). An oversized or malformed frame is treated the same way. A frame with the wrong owner, mode or link count is an error, not a restart.

## Strings are raw in the file

Labels, values, placeholders and descriptions are the guest's strings, unchanged. The legacy resolver compares a saved label with the live one exactly, so a stored `"Line one\nLine two"` must stay that way. Escape them where they reach a terminal or a caller: `RefRow.Terminal()`, `LabelSummary.Terminal()` and `LabelMatch.Terminal()` remove control characters and complete escape sequences, and `Tree.Labels` and `Tree.MatchLabels` already do it. Matching (`wait-for`, `find`) compares the raw label. Never print a `RefRow` without `Terminal()`.

## Projection matches Python

`BuildRefRows` is checked against Python's `rows_of` by `TestRowsMatchPythonOnEdgeTrees`: an unnamed node, secure or not, is dropped when its frame is missing, under 10 points, or covers the screen; coordinates round like `round(x, 1)` (the exact decimal value, so 100.35 becomes 100.3 and 33.45 becomes 33.5).

## Orientation

`scene-orientation` is guest-written. Its first field is parsed as an integer; a missing record, an oversized record, or anything other than 1 to 4 means portrait, as in the legacy reader. A guest that can write garbage can already write any valid orientation, so the fallback grants nothing. A record that is not a lone regular file owned by the host user is refused. A handler that sees `FROSTLINE_INTERFACE_COORDS=0` in the caller's environment uses `ObservationSession.WithDisplayPoints`, which reads the display unrotated.

| Field | JSON type | Meaning |
| --- | --- | --- |
| `t` | number | Host Unix seconds when the frame was published. Python expires it after 3600 seconds. |
| `gen` | positive integer | Screen generation. The legacy writer increments the previous generation and initializes new runs with a random 48-bit value plus one. |
| `active` | boolean | Whether input may resolve this frame. A mutating action invalidates it before dispatch. |
| `scope` | string | `buttons`, `fields`, `text`, `all` or legacy `full`. Reapply the same filter when resolving against the live tree. |
| `rows` | object | Keyed by the dense base ref `@eN`. Each value also carries `base` and full `ref` in the form `@eN~sG`. |

Each row carries `label` (string or null), `role` (button, tab, switch, link, field or text), `c` (two interface coordinates), and `f` (four interface coordinates, or null). Optional fields are `desc`, `value`, `placeholder`, `selected`, `checked`, `heading`, and `keyboard`. Secure fields use the label `<secure field>` and exclude value and placeholder.

Ref resolution requires a matching active generation and a fresh live tree. A saved row matches its current row when label and role agree and each center coordinate differs by at most six points. A bare base ref cannot authorize input.

## One odd node does not reject the tree

The payload as a whole must be bounded, UTF-8, strict JSON and `status: ok`; otherwise the read fails. Inside it, `guest.ValidateTree` keeps what the legacy reader kept and records the rest in `Tree.Skipped()` (and the count of dropped nodes in `LabelSummary.Skipped`, absent when zero):

| Node | Result |
| --- | --- |
| Duplicate ID, a parent that is missing, listed later or its own descendant, a negative ID, depth or size | kept as sent. The ancestry walk is bounded to 32 steps and ID lookup is last-wins, as in Python. |
| Frame with a length other than 4 | kept, frame cleared (`frame-arity`), as Python treats `f` of the wrong length as none. |
| Center with more than 2 values | kept with the first two (`center-arity`), as Python reads `c[0]`, `c[1]`. |
| Center with one value | dropped (`center-arity`). |
| A coordinate with magnitude above 2^24 | dropped (`coordinate-range`). |
| Not an object, a field of the wrong type, a number outside float64 or an ID outside int32 | dropped (`malformed`). |

Where Go and Python differ on a node:

- A node with a one-value center: Python raises; Go drops the node.
- A node with an on-screen center and a frame beyond 2^24: Python keeps the huge frame; Go drops the node.
- A node with a field of the wrong type (a number for a label, a string for a flag) or an ID outside int32: Python keeps the node and uses the field as it can (`str()` of a number, a Python integer of any size); Go drops the whole node, records it as `malformed`, and keeps the rest of the tree. Go never guesses at a field's meaning.
- Duplicate IDs agree: both keep every node, and an ancestor lookup by ID finds the last node with that ID (`TestRowsMatchPythonOnEdgeTrees` has a case in each direction).

[Python golden](testdata/rows-python.json) records the buttons projection of the sealed B10 observe fixture with fixed host time and the corpus generation.

## Who may read, and how numbers are written

- **Read gate on team boxes.** `look` and `screenshot` apply Python's read gate (`frostline_users.code_read_denial`, as `authz.ReadDenial`) in the native handler, because the answer depends on the session's run owner. A member or admin account reads its own devices, its own default device while nothing owns it yet (a call with no `--device` runs there), and the runs it owns; another member's device is refused with Python's words. Boxes without a users group, and root and the service account on a team box, read every device; root and the service account are refused from a Code Mode run on a team box, as Python refuses them (no run is owned by either). `status` (#1573) still lets them through; that difference is shared with it and not changed here. The reviewer's own oracle (`service/authz/testdata/gen_read_oracle.py`, 910 cases over members, an admin, the service and root) runs through the real `readGated` wrapper in `TestReadGatedMatchesTheReviewersOracle`. `service/authz/testdata/gen_read_cases.py` asks the real Python gate for 720 cases and the Go gate must give each answer.
- **Admin on an unowned run.** On a box with no users group, `ownsDevice` lets the admin, root and the service account act on a run that has no owner record, where Python's `read_denial` would refuse an admin that is not the service account. On a team box the read gate above decides first and treats an admin like a member. The difference is only on single-user boxes, where the admin can already act as the service user through sudoers. A role added later is refused (an allow-list).
- **Numbers.** Python writes `round(v, 1)` as a float, so a whole value is `55.0`. `observe.PyFloat` writes the same text for label rows, `--only` rows, `changed_share` and `blank_pct`, and `TestNativeLabelRowsWriteTheNumbersPythonWrote` compares the native rows with the ones Python recorded. Raw guest values in hidden-node records are written as Go writes a float64 (`409`, not `409.0`); Python writes what the guest sent.
- **Direction controls.** `TerminalText` writes the embeddings, overrides and isolates (U+202A to U+202E, U+2066 to U+2069) as visible `\uXXXX` text in every output (human and JSON), so a guest label cannot reorder the line it is printed in. The plain marks LRM and RLM (U+200E, U+200F) pass unchanged, so right-to-left labels print and match as Python prints and matches them; joiners (ZWJ, ZWNJ) and the other format characters pass unchanged too.
- **Backlog (r3 N1).** `readGated` reads the session record and the handler then opens the observation again. For a member outside Code Mode the handler does not re-run the read gate against the pinned observation's owner, as Python re-checks at delivery. Another member cannot start a session on a member's reserved default device, so no path to a wrong read is known; the re-check would close it cheaply and is on the backlog.


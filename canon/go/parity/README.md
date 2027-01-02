# CLI parity corpus

The first set was recorded on a test box from sealed Python kit 4.37.16, recipe
`d67146c8151b`, with the Hello SwiftUI fixture. The lifecycle plan records
`up`, `wait` and `down`.

Each `corpus/<verb>/<case>/case.json` records a call and its result. Stream,
stdin and small file bytes use base64. Artifact entries also carry the file
mode, size and SHA-256. Evidence paths supplied to the recorder are captured
under `result.records`. The Go comparator checks file and record bytes,
digests and modes. It checks the count, order, status and errno of input
receipts when the baseline has lab evidence. The plan number is a
run-local identifier. The raw session, frame and receipt bytes under
`trace` are available to tests that script observation ports. Per-verb
masks apply only to stdout and stderr.

Build from `canon/go` with the repository Go toolchain.

```sh
go build -o /tmp/corpusdiff ./parity/cmd/corpusdiff
go test ./parity/...
```

The recorder and the replay on a live device are not in this repository. A case can choose an 80-column stdout terminal via
`tty`, set a wall timeout, embed input files, and opt into device name substitution with `{device}`. `{home}` in the
environment is the replaying caller's home directory.

Call `parity.Replay` from Go tests with the real dispatch entry point and port
fakes. The callback receives the request and recorded evidence. The
comparator retains the expected output separately.

The Wave 2 extension uses the same Hello device and runs after the initial
live cases. It adds examples for held and repeated input, pan easing,
compact look rows, native screenshot output, exact disappearance, and
masked screen settling. Its secret-typing input is synthetic.

Observe PNG parity may use the SHA-256 of the decoded image. Its input is
two unsigned big-endian 32-bit words for width and height, followed by
straight RGBA8 in row-major order. The dimensions, orientation, and every
decoded channel must match. This rule applies only to PNG payloads selected
for equivalence by the caller. Artifact names, modes, exit codes, and other
reply fields still use the ordinary comparator. Invalid PNGs and missing
artifact bytes cannot establish equivalence. Original encoded hashes remain
in the evidence so a compression change is visible.

A `png-file` mask selects artifact names by regular expression. It checks
the recorded size and encoded digest against each file's bytes before
comparing decoded pixels. Other artifact names stay byte-exact.

A `png-json` mask selects the top-level `image_b64` or `png_b64` field
by name. It replaces only the base64 string with the decoded pixel digest,
leaving the remaining JSON bytes in place. Where a reply exposes the
compressed byte count, record its value from the actual encoding and mask
only that named encoding-dependent count when comparing different encoders.

## Noise masks for verbs that read a live device

Every mask carries a one-line reason. These kinds drop run-to-run noise without hiding behaviour:

- `json` compares a JSON reply as JSON (key order, spacing and number formatting are not behaviour).
- `json-drop` names top-level fields of a JSON reply, separated by commas, that are removed from both sides after
  the reply is put in canonical form: timings, process IDs, device and run names, log sources. Nested fields and
  fields that are not named still count, including a field that appears on one side only.
- `file-name` is a regular expression rewritten to `<masked>` in produced file names on both sides (names that carry
  a time of day). Two files that mask to the same name stay two files, so a mask never hides a file.
- `file-presence` selects produced files, by masked name, that must exist on both sides but whose bytes are not
  compared (a saved tree that holds the status-bar clock). A missing or extra file still counts.
- `stdout` regular expressions mask text, such as the simulated status-bar clock.

`masks/{find,ocr,ui-tree,status,logs,expect,wait-stable}.json` use these.
`TestShippedMasksAreWellFormed` loads every mask file. Checked offline against the 4.37.19 baseline corpus and the
lab replay: every case passes, and a changed non-noise field (a label, a state, a cursor, a count) still fails.

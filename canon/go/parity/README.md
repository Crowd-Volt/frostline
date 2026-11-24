# CLI parity corpus

The first set was recorded on parity2 from sealed Python kit 4.37.16, recipe
`d67146c8151b`, with the Hello SwiftUI fixture. The lifecycle plan records
`up`, `wait` and `down`. The lab proof runs the lifecycle cases at the
start and end of the device session. Include `--evidence-user` to verify
input receipts against the recorded counts and outcomes.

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

On an assigned lab host with the candidate kit installed, run the proof from
the checkout root. It starts and stops a dedicated named device.

```sh
python3 canon/proofs/corpus_lab.py canon/go/parity/corpus /tmp/parity-run \
    --binary /usr/local/sbin/frostline --diff /tmp/corpusdiff --evidence-user frostline
```

For recording, pass `corpus.py record CORPUS --plan PLAN --binary BINARY
--device DEVICE`. The recorder runs cases in plan order and writes a new
case file per call. A case can choose an 80-column stdout terminal via
`tty`, set a wall timeout, embed input files, and opt into device name
substitution with `{device}`. Use `{home}` in the environment for the
replaying caller's home directory.

Call `parity.Replay` from Go tests with the real dispatch entry point and port
fakes. The callback receives the request and recorded evidence. The
comparator retains the expected output separately.

The Wave 2 extension uses the same Hello device and runs after the initial
live cases. It adds examples for held and repeated input, pan easing,
compact look rows, native screenshot output, exact disappearance, and
masked screen settling. Its secret-typing input is synthetic.

The lost-reply proof exercises the sealed Python service directly on a
dedicated lab device. It blocks the reply pipe, waits for the device input
receipt, and kills that one service process. A passing run records one
completed receipt and zero reply bytes. For example, after launching a
ready device whose session name matches its device name, set `device` to
that name and run from the repository root.

```sh
sudo -n -u frostline /usr/bin/python3 - \
    /opt/frostline/bin/frostline "$device" "/var/lib/frostline/runs/$device/session.json" \
    tap 20 500 --no-wait < canon/proofs/corpus_lost_reply.py
```

Use `--stdin-b64` before the service binary for a synthetic stdin fixture.
Keep the fault probe on its own device so output receipts can be attributed
to the call.

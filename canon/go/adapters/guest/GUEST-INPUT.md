# Guest input contract

The host selects the directory anchor, relative path, expected UID, and
session scope. Open requires Linux openat2 and refuses links and mount
crossings beneath the anchor. ReadDir returns only names. Use ReadFile to
check each selected entry again.

A Snapshot owns a bounded copy. Source records the pinned directory and
file identity, size, timestamps, and UID. Changes detected during the
copy cause ErrChanged. Filesystem metadata cannot establish freshness or
guarantee that a shared-memory writer published a coherent record. Use
the producer's sequence checks where the format provides them.

Every format reader must:

- Check lengths, counts, dimensions, and offsets before indexing or
  allocating. Bound work and memory independently of guest-supplied values.
- Check binary record sizes and versions. For JSON, require valid UTF-8,
  a single value, bounded nesting, and unique keys. Reject NaN and infinity.
- Check freshness and generation against host-owned session state and
  host time. Bracket observations with generation checks before returning
  them. Preserve Source on validated observations.
- Treat PIDs, paths, argv, environment, UIDs, and readiness reported by
  the guest as data. Privileged operations require independent host
  authority, such as a verified pidfd and cgroup for a PID.
- Strip or escape terminal control characters, including ANSI and OSC
  sequences, before rendering labels or log text. Treat guest text in
  agent replies as untrusted data.

The link-count check assumes the host's `fs.protected_hardlinks=1` policy.
Detected growth past the configured limit returns ErrTooLarge.

A format adapter returns a typed observation with provenance, such as
the presentation record or AX tree. The service uses the sealed
`model.Observation` union at the evidence port and checks it with
`model.ValidateObservation`. Raw bytes and Snapshot values stay in
adapters. Privileged ports take host-authorized requests and receipts.
They must never take a guest observation as authority.

## Budgeted reads (ruling 36)

Guest data is never bulk-read in the shared core. A scan or parse that
grows with guest input runs in the device's own process, and the core
reads that process's small host-owned result. Every guest read, there or
here, goes through this package, and nothing else opens a guest folder:

- A host record's path to a guest folder is a `model.GuestPath`, and
  `OpenPath` pins it beneath the pinned state folder with no link on the
  way. Only this package unwraps the path; the archtest
  (`guest_paths_test.go`) fails any other reader, and every raw-read
  allowlist entry names the host-owned thing it reads.
- One `Budget` per call bounds every step a guest can lengthen: bytes
  (`Follow`, `ReadFileIn`), folder entries (`List`), levels (`Sub`),
  files, and lines or records a format reader parses (`Line`). The
  context is the wall time. A spent budget makes the answer partial
  (`Short`), never an error and never a read past the bound.
- `Follow` reads append-only logs from a `Mark` (device, inode, birth
  time, offset, and the 16 bytes before the offset) and never reads past
  the size the file had when opened. It restarts a log that was replaced,
  cut below its mark, or cut and written again past it (unless the 16
  bytes before the mark happen to match). On a filesystem without birth
  times, a new file that reuses the inode at a larger size is not told
  apart. A log it could not move on (no more budget than a chunk may
  keep) is left for the next call. `List` takes entry types from the
  folder (no call per entry) and leaves out names that are not plain,
  still spending them (a guest can hide only its own file that way).
- `ReadFileIn` charges a file's whole size before it copies a byte, so a
  file changing under the copy costs what it read. `Identify` names a
  file without reading it and spends a file whether it opens or not.
- A `GuestPath` never leaves as text: it prints as `<guest path>`, and
  encoding it to JSON fails. The host's own path-taking helpers take a
  `model.HostPath`. In the host record types, every folder-like field is
  one of the two, or a named host field with its reason
  (`archtest/guest_paths_test.go`); the rule covers folders a guest owns,
  not host folders that hold guest-driven content (a run's logs).

Before review, every new reader runs `guesttest.Check`: a huge folder,
deep and wide nesting, a huge line, invalid UTF-8, links, cycles and
magic links, special files, a file growing while it is read and one
swapped while it is read. It must stay within its time and allocation
bounds and never return text from outside the guest folder.

## Accepted by-path uses

- A program in the device prefix run by the tool runner
  (`canon/stack/tools/frostline_exec.py`, behind `device spawn` and the
  test runner): the runner reads the program's header through the
  guest-file door, then hands its path to the loader (mldr), which opens
  it again by path. A program swapped in
  between is only another program the device runs: mldr runs under the
  same Landlock restriction as the tool, and the program is the guest's
  own, so the swap reaches nothing the guest's program could not reach
  itself. Passing mldr a descriptor path (`/proc/self/fd/N`) instead
  would break its executable-path mapping.

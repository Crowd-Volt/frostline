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

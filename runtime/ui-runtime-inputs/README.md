# Additional UIKit runtime inputs

This component only selects, copies, hashes, transfers and independently
composes files from the already acquired iOS 26.5 simulator runtime (23F77).
It executes no Apple image, launches no simulator and changes no loader,
provider, protocol, h16 lock or old input tree. The SDK build 23F81a supplies
no runtime input here. All Apple bytes and large generated metadata remain
under ignored `.local/` directories.

The fixed full acquisition receipt is
`a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231`,
with manifest
`0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9`.
The frozen base receipt is
`411636ccb17fe63a95f508d3a6d421c28a5cf1e8c8d924631961b9ee25684912`,
with manifest
`55185df4497d794b68e9aa4036038a5099d387aaacbc171441f59c30d274a25b`.
The full archive remains paused; this workflow never reads or resumes its parts.

## Selection and provenance

The actual fixture is copied from ARM for **static parsing on the Mac**.
Its SHA-256 must equal the `native_header` pin in committed result
`d39dc58a3874d40d3aa1ed28278f5fed77ef5538`; its source is
`3327305c8b214a0876b219dd6fc107b06c8d1efd`.
The existing, unchanged `../arm-bootstrap/closure.py` computes the union of
the fixture's actual dylib load commands, the old loader/libSystem starts,
and UIKitCore. It follows load, weak, reexport, upward and lazy edges,
records weak misses and refuses escaping or absolute symlinks.
Only the three original Darling kernel/platform/pthread exceptions apply.

`inputs.py plan` checks every selected image against the pinned full
manifest and selects paths absent from the base. It separately includes
the Info.plist of each selected framework where present, preserving any
safe symlink chains. Its `delta-selection.json` retains the full static
closure metadata; `complete` describes that graph, while `subset_members`
explicitly selects **only the delta and framework metadata**.

The unchanged `../arm-inputs/acquire.py build --include-list ...
--subset-of FULL_DIR --bundle SIMRUNTIME --threads 2 --out NEW_DIR` archives
that delta, with its four mandatory identity files and ancestor directories.
Its receipt binds the bytes, modes, mtimes, symlinks, source identity, tools,
archive parts and original full manifest. Run compression with `nice -n 10`.
The whole old subset is neither recompressed nor sent again.

Only framework Info.plists are included as resources. No complete resource,
font, asset, service, dlopen or future filesystem-open closure is claimed.
The static C-string observations remain evidence, not a measured open trace.

## Transfer and independent composition

`transfer.py` accepts a hash-pinned inventory of input files and source Git
bundle, makes a new private directory on each destination, and sends each
file once over SSH. It disables agent forwarding, bounds connection and
file-transfer times, verifies each incoming file before rename, and keeps
raw commands/stdout/stderr and partial bytes on failure. It never deletes
or reuses previous staging. Linux verification has no Mac/proxy dependency.

Source travels as a Git bundle into new checkouts. The existing
`verify_extract.py extract` authenticates and extracts the delta into a new
directory. Neither extraction nor composition writes to the frozen base.

`inputs.py compose --base BASE_TRANSFER --full FULL_METADATA --delta DELTA
--base-tree OLD_SIMRUNTIME --delta-tree NEW_DELTA_SIMRUNTIME
--delta-receipt SHA --plan PLAN_JSON --dest NEW_DIR` re-verifies both source
trees, checks the full manifest independently, refuses conflicting duplicate
paths, then copies through the existing `SafeTree` descriptor-based writer.
Identical overlaps are declared individually. File copies have independent
inodes; any hardlinks are internal to the new tree. It re-verifies both
sources afterward and verifies the complete combined tree, including
unlisted files. A failure leaves its new output intact for inspection.

The result contains a complete `manifest.jsonl`, exact `additions.json`,
`overlaps.json`, before/after checks and a new `receipt.json` binding both
receipts, the full source identity, source Git commit and file hashes.
The dyld_sim/libdyld bytes remain the old h16 core bytes. This is a **new
diagnostic input root**, not a relabeling of earlier formal qualification.
`inputs.py verify --directory NEW_DIR --receipt SHA --out NEW_FILE` repeats
the combined-tree check without requiring the Mac.

On Linux, run these Python tools serially under
`taskset -c 4,5 prlimit --as=12884901888 -- nice -n 10 python3 -B -I ...`.
The private raw logs and small committed acquisition metadata identify the
actual paths and hashes delivered. No iOS binary execution is part of this
component.

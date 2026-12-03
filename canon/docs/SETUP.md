# frostline setup: the genuine iOS runtime on Linux (canon4.8)

`frostline setup` gets the real iOS 26.5 (23F77) simulator runtime onto a Linux machine. It downloads it from Apple
anonymously, decrypts and extracts it, verifies every file, and seals it as Frostline's runtime base layer. No Mac, no
Apple ID and no root are needed. The tool is `stack/tools/frostline_setup.py` (harness H10); `frostline setup ...` runs it.

```sh
frostline setup                 # download + verify + seal into ~/.cache/frostline (about 10-15 min, 28-39 GB peak)
frostline setup --status        # what is installed / in progress
frostline setup --verify [--deep]   # re-check the sealed layer (metadata; --deep rehashes all 524,052 files)
frostline setup --import-from DIR   # use a runtime you already have (Xcode / Mac export), no download
frostline setup --list          # pinned builds
```

Every claim below is marked MEASURED (main lab, arm64, 2026-11-05) or INFERRED.

## What it does

| step | how | MEASURED (main lab, 23F77 arm64) |
|---|---|---|
| 1. resolve | Anonymous `POST https://gdmf.apple.com/v2/assets` (AssetType `com.apple.MobileAsset.iOSSimulatorRuntime`, audience `02d8e57e-…`, `RequestedBuild` from the pinned table). The TLS chain is checked against Apple's root CA (vendored, pinned sha256 `b0b1730e…`); Linux trust stores lack it. The record must match the pin: build, arch, `_DownloadSize` 8,522,825,728 and `_Measurement-SHA256` = the pinned archive sha256. | the record's measurement equals the pin |
| 2. download | Single-stream HTTPS from `updates.cdn-apple.com` into `archive.aar.part`, with `Range` + `If-Range` (ETag) resume, strict `Content-Range` checks, retries with backoff, and re-resolving the URL on 403/404/410. SHA-256 is computed while streaming; on resume the existing prefix is re-hashed first. The archive must equal the pin `a0872c9d…`. | 8.52 GB in ~40 s (~200-250 MB/s); killed at 3.44 GB and resumed: 5.08 GB more in 47.8 s, sha OK |
| 3. decrypt | Pinned `ipsw fw aea` (bounded memory: 32 MiB segment budget). The anonymous `ArchiveDecryptionKey` lives only in memory and in a mode-0600 config file inside a mode-0700 dir, deleted in `finally`; never argv, env or logs (the log is scanned, and the key would be redacted). | 46.9 s, ipsw max RSS 377 MB, key file removed, key never in the log |
| 4. unpack | Built-in streaming AppleArchive/PBZX reader (AA01 → LZMA blocks, ≤ 2×jobs blocks of ≤ 64 MiB in flight); writes only the pinned DMG member `AssetData/Restore/094-56039-099.dmg` (8,494,282,293 bytes). The encrypted archive is deleted after decrypt (`--keep-archive` keeps it); the decrypted AA01 after unpack. | 82.7 s, RSS 435 MB |
| 5. extract | Vendored 7-Zip 23.01 (`7zzs`, static) extracts only `…/iOS 26.5.simruntime/Contents/Resources/RuntimeRoot/*` from the LZFSE DMG's APFS volume; no FUSE, no mount. Then the DMG is deleted. | 286 s; 7-Zip max RSS 1.1 GB |
| 6. repair | 7-Zip refuses 4 relative links it deems "dangerous" and rewrites 178 absolute links as `<output dir>/target`. Both are restored to Apple's exact link text from the pinned manifest (structured metadata, not parsed warnings). | 4 restored, 178 un-prefixed |
| 7. verify | Every entry against the pinned full manifest `0bd90aa9…` (non-Apple metadata: path, type, size, sha256, link text, exec bit): missing/extra/type/size/sha256/link mismatches must all be 0. SystemVersion must say 26.5/23F77, key binaries (Foundation, UIKitCore, libSystem, dyld_sim) must be arm64 Mach-O, and the census must show no non-arm64 thin or fat-without-arm64 binaries. | 727,770 entries (524,052 files, 317 symlinks, 203,401 dirs, 16,907,322,654 bytes), all 524,052 sha256 equal, 0 mismatches; Mach-O 5,311 thin arm64 + 3 fat-with-arm64, 0 other; 112 s |
| 8. seal | lab 2's `base_layer.py make` (P76 format): read-only tree (dirs 0555, files 0444/0555), `inventory.jsonl.xz`, `receipt.json` with a stat digest. The receipt's sha256 is the pin the recipe records. | `complete: true`; 196 s |
| 9. publish | Atomic `rename` of the staging dir into `runtimes/<key>/` + `runtimes/<key>.setup.json` (provenance, no key) + logs; `work/` removed. | run 2 receipt `8c6c2498…` |

Total (MEASURED): run 1 about 11.6 + 5.0 min (it stopped once at verify, fixed and resumed); run 2 13.6 min with the
download interrupted on purpose and resumed, while another 17 GB job ran beside it. Peak cache disk was 27.4 GB
allocated (external `du` sampler every 2 s) and `/` never went below 183 GB free. The setup process's max RSS was 3.66 GB
(manifest + inventory in memory during verify/seal).

## Requirements

- Linux arm64 or x86_64, Python ≥ 3.10 (stdlib only), GNU `find`, outbound HTTPS to `gdmf.apple.com`,
  `updates.cdn-apple.com`, `github.com` and `www.7-zip.org` (the last two only when the tools are not vendored).
- Disk: about 40 GB free during setup (peaks MEASURED: 27.4 GB main lab, 27.9 GB fresh VM, 38.5 GB lab 4), then 17 GB for the runtime. Each stage checks free space
  first and refuses to leave less than `--min-free-gb` (default 10; the lab uses 50).
- Memory: about 4 GB (3.66 GB MEASURED).

## Pinned tools (`stack/setup/tools.json`)

Setup verifies each fetched archive and checks the executable against its own SHA-256 pin before use.
The default streaming path uses libcrypto for AEA decryption. When streaming is unavailable, file-based setup fetches
`ipsw` if it needs to decrypt an archive and has no verified local copy. To prepare that helper ahead of time, supply the
pinned executable at `DIR/ipsw/ipsw` with `--tools-dir DIR` or build a kit with `build.sh --include-ipsw`.

| tool | version | linux-arm64 binary sha256 | linux-amd64 binary sha256 | use |
|---|---|---|---|---|
| ipsw (blacktop, MIT) | 3.1.742, commit 9d9a57ce | `4448d8d7…` (static) | `d8b74ce1…` (static) | AEA decryption only |
| 7-Zip (LGPL) | 23.01 `7zzs` | `68e7b4df…` (static) | `b81c37ac…` (static) | DMG + APFS extraction |
| Apple Inc. Root CA | `AppleIncRootCertificate.cer` | sha256 `b0b1730e…` | | trust anchor for gdmf only |

The pinned manifest `stack/setup/manifests/ios-26.5-23F77-arm64.manifest.jsonl.xz` holds Apple's file metadata and
hashes, not Apple binaries. Frostline hosts no Apple runtime, archive or key.

## Cache layout

`$FROSTLINE_CACHE`, else on an installed kit `$FROSTLINE_STATE/cache` (default `/var/lib/frostline/cache`; the only location the installed docs use), else `$XDG_CACHE_HOME/frostline`, else `~/.cache/frostline`; or `--cache-dir`. canon4.10: after sealing, an installed kit derives its launch inputs from the layer (`frostline setup --derive`, `--xctest-platform DIR`; QUICKSTART.md). One `flock` per cache.

```
runtimes/ios-26.5-23F77-arm64/{RuntimeRoot/, inventory.jsonl.xz, receipt.json}   sealed base layer (read-only)
runtimes/ios-26.5-23F77-arm64.setup.json                                          provenance, receipt sha256, timings, checks
runtimes/ios-26.5-23F77-arm64.setup-logs/{decrypt,extract}.log                    capped tool logs
tools/ipsw/<version>-<platform>/ipsw                                              cached legacy AEA helper
tools/<tool>-<version>-<platform>/                                                other fetched tools
work/ios-26.5-23F77-arm64/                                                        only while running (resume state)
```

Resume is per stage: `work/<key>/state.json` records `download → decrypt → unpack → extract → verify`, and rerunning
`frostline setup` continues from the last completed stage. An already published runtime is re-verified and reused
unless you pass `--force`.

## Using an existing runtime (`--import-from`)

On an installed box the runtime is in the shared store, which the installer writes:
`sudo bash install.sh --yes --import-from SOURCE` (MEASURED 12-02 from the runtime `.dmg`, Apple's domains unreachable:
every file matched, the shared-cache builder was kept, 15m 41s on a 4-vCPU VM).

The source can be a `RuntimeRoot`, an `iOS 26.5.simruntime` bundle, a directory containing one, or Apple's runtime
`.dmg`. Root never parses a `.dmg` you name: 7-Zip unpacks it as `frostline-extract`, a system account with no login
that the installer creates, in process and network namespaces of its own, and root copies what it wrote into files of
its own before using any. The file must be readable by every account (`chmod a+r`). The installer warns when an account
other than root and you can change the file or a folder above it. On a Mac, `xcodebuild -downloadPlatform iOS
-buildVersion 23F77 -architectureVariant arm64 -exportPath DIR` downloads it; with Xcode 26.4 and later it writes a
`*.exportedBundle` folder, and the file to pass is the large `.dmg` in its `Restore/` folder (INFERRED from Apple's
release notes and public reports, not run). Take the Apple silicon (`arm64`) variant: the universal one holds other
files, which the verify refuses (INFERRED). A tree is copied (`cp -a --reflink=auto`); both go through the same repair,
verify and seal steps. Empty manifest directories missing from the source are created; they carry no content.

MEASURED: importing the Mac-copied runtime (`<the Mac-copied RuntimeRoot>`) took
13.7 min under contention. It created 30 empty directories the Mac's delta copy had omitted (including `private/var`,
unreadable on the Mac), all 524,052 files matched, and the receipt was `b778243f…`.

## Moving a prepared runtime (`--export` / `--import`, canon4.24)

`frostline setup --export FILE` writes this machine's sealed runtime to one zstd file (`-` = stdout).
`frostline setup --import FILE` (`-` = stdin) sets up another machine from it, with no download:

    ssh built-host 'frostline setup --export -' | frostline setup --import -

The file holds bytes only: the RuntimeRoot files in the pinned manifest's order, then the three runtime tools. The
pinned original builder is rebuilt from the retargeted copy and checked against the manifest. Everything else comes
from the importer's own pinned manifest: which entries exist, their types, sizes, modes, mtimes, link texts and sha256.
The import streams each file through the same unpacker as a download, hashes it against the pin while writing it, and
stops at the first mismatch. Then it seals the tree on this machine (a new receipt, since the stat digest holds this
disk's inode numbers) and rebuilds the runtime tools. After that come the steps a download runs: derive, lab 2's
verify (which records custody), and the Settings prewarm. Host-bound state is never imported: custody, the verify
cache, verdicts, resource views, the shared cache, order records and machine.json. A flipped byte, a truncated file,
trailing bytes or another build's header are refused before anything is published.

MEASURED, fresh 4-vCPU VMs, StandardSSD: export 150 s, 8.56 GB. Import 547.9 s in total, of which 283 s is the unpack
(disk-bound). A tampered stream was refused in 8.8 s. See FOOTPRINT.md for the breakdown, and SLIM-PROFILE.md for the
image-based variant that would bring the import under 3 minutes.

## Downloaded vs the Mac-copied runtime (MEASURED)

`valtools/c48/compare_runtime.py` compared setup run 1 with `runtime-full-23F77`:

- 524,052 files, 317 symlinks and 16,907,322,654 bytes on both sides;
- 0 type, size, symlink-text or exec-bit differences;
- all 3,005 sampled sha256 equal (seed 48, including SystemVersion `9c44df04…`, dyld_sim, libSystem, Foundation and UIKitCore);
- the only difference: 30 empty directories present only in the download (in the manifest; the Mac copy omitted them).

Setup's own verify also matched all 524,052 files against the pinned manifest.

## Using it in canon

`stack/runtime-base.json` names the layer (`{"path": …/runtimes/ios-26.5-23F77-arm64, "setup": ….setup.json}`).
`seal.py seal` records it as `runtime_base` in the recipe: receipt pin, build, counts, inventory sha256, stat digest
and the setup provenance sha256. `launch.py` passes `--runtime-base-layer` by default for `frostline up --app`
launches and for the lab's React Native app only with `--variant rtbase`. That app needs nothing from the layer and its frames are the same with
it (MEASURED), so it skips the layer's ~20 s launch cost by default. `nortbase` turns the layer off.

The resource view (P76, lab 2) never serves the layer's `private/var` (P79): that is the simulator's per-device data
area. A launch-time cache (P80, `$FROSTLINE_STATE/protected/layercache`, variant `nolc` turns it off)
keys lab 2's full verify and the view plan by a metadata fingerprint of every layer entry.

## Adding a build

A runtime build is one descriptor file, `canon/stack/runtimes/<ios-VERSION-BUILD>.json` (schema 2; the kit ships it
as `stack/runtimes/`). `frostline_setup.BUILDS`, the base layer's manifest pins (`base_layer.MANIFESTS`) and the
additions pins (`additions.RUNTIME_PINS`) are generated from it; nothing in the code names a build. The descriptor holds:

- platform, version, build, arch and the Mach-O cpu type;
- the DVT identifier, the asset type and the audience;
- the archive bytes and sha256 (equal to the Pallas `_Measurement-SHA256`), the DMG member and its bytes;
- the volume's `RuntimeRoot` path, the full manifest path and its decompressed sha256, and the APFS layout (or null);
- `pins` (base layer manifest; additions receipts and the libobjc trampolines file) and `capabilities` (named
  behavioural differences such as `scene_regions`, each with MEASURED/INFERRED evidence and a scanner probe);
- `status`: `partial` until the patch anchors are scanned (`runtime_anchor_scan.py verify --image ...`), then `complete`.

Then add the build's full manifest (made once from a verified tree, for example a first `--import-from`) to
`stack/setup/manifests/`. A partial runtime is set up only on request (`frostline setup --key KEY`) and is listed by
`--status` only once installed. Validate with `python3 canon/stack/runtimes/runtime_descriptor.py validate --key KEY`.

## Licensing (INFERRED)

Anonymous access is not a license grant. Apple's Xcode and SDK agreement limits simulator use to Apple-branded
hardware. Each user downloads their own copy; Frostline ships no Apple files or keys. Legal review is pending (setup
spike REPORT).

## Sandboxed code mode and restricted SSH keys

An enabled `frostline run` lets a Frostline-only SSH key execute JavaScript or TypeScript and use the member's typed device operations. The worker requires a systemd user manager with cgroup v2 memory, pids and CPU delegation. On a server, enable the user manager with `loginctl enable-linger USER`.

Code mode requires Linux 6.7 or newer with Landlock ABI 4 (enabled in the stock Ubuntu 24.04 kernel) and a systemd user manager with delegated cgroup v2 CPU, memory and task controllers. It needs no user namespace and no AppArmor profile: the worker contains itself with Landlock, seccomp and no_new_privs, so the Ubuntu 24.04 restriction on unprivileged user namespaces does not affect it. To check a member account, run `frostline doctor` as that member: the `code mode sandbox` row starts the contained worker as the member and names the fix when it cannot.

Code mode is on by default on every installation, team or single-owner, as long as the verified worker can run. An administrator turns it off with `--no-code-mode` at install or by writing `off` to `/etc/frostline/run`; writing `on goru` there turns it on explicitly. Use `frostline run -` to keep script text out of the command line.

# frostline setup: the genuine iOS runtime on Linux

`frostline setup` gets the real iOS 26.5 (23F77) simulator runtime onto a Linux machine and seals it as Frostline's
runtime base layer. Its MEASURED figures are from 2026-11-05, on canon 4.17 or older, unless a line says otherwise; today's
install times are in [the numbers](../../docs/numbers.md#install). It has two routes:

- **download** (the download kit): it downloads the runtime from Apple anonymously, decrypts and extracts it, and verifies
  every file against the pinned manifest. No Mac, no Apple ID and no root are needed. The route lives in
  `stack/tools/frostline_fetch.py`. A kit that carries no manifest (the public kit: no list of Apple's file hashes, so no
  APFS layout either) checks the download by the runtime's fingerprint instead
  ([Download without a manifest](#download-without-a-manifest)).
- **import** (every kit): `--import-from` takes the user's own copy, and it is checked against the runtime's pinned
  fingerprint ([Using an existing runtime](#using-an-existing-runtime---import-from)). The **import-only kit**
  (`canon/stack/kit/kit_variant.py`) has only this route. It carries no Apple-derived file list, no Apple
  download address and no decrypt path.

`frostline setup` runs `stack/tools/frostline_setup.py`. The table below is the download route.

```sh
frostline setup                 # download + verify + seal into the cache (about 10-15 min, 28-39 GB peak)
frostline setup --status        # what is installed / in progress
frostline setup --verify        # re-check the sealed layer (add --deep to rehash all 524,052 files)
frostline setup --import-from DIR   # use a runtime you already have (Xcode / Mac export), no download
frostline setup --list          # pinned builds
```

Measurements below are from ARM64 Linux test VMs (iOS 26.5 build 23F77, arm64).

## What it does

| step | how | MEASURED (23F77 arm64) |
|---|---|---|
| 1. resolve | Anonymous `POST https://gdmf.apple.com/v2/assets` (AssetType `com.apple.MobileAsset.iOSSimulatorRuntime`, audience `02d8e57e-…`, `RequestedBuild` from the pinned table). The TLS chain is checked against Apple's root CA (vendored, pinned sha256 `b0b1730e…`); Linux trust stores lack it. The record must match the pin: build, arch, `_DownloadSize` 8,522,825,728 and `_Measurement-SHA256` = the pinned archive sha256. | the record's measurement equals the pin |
| 2. download | Single-stream HTTPS from `updates.cdn-apple.com` into `archive.aar.part`, with `Range` + `If-Range` (ETag) resume, strict `Content-Range` checks, retries with backoff, and re-resolving the URL on 403/404/410. SHA-256 is computed while streaming; on resume the existing prefix is re-hashed first. The archive must equal the pin `a0872c9d…`. | 8.52 GB in ~40 s (~200-250 MB/s); killed at 3.44 GB and resumed: 5.08 GB more in 47.8 s, sha OK |
| 3. decrypt | Pinned `ipsw fw aea` (bounded memory: 32 MiB segment budget). The anonymous `ArchiveDecryptionKey` lives only in memory and in a mode-0600 config file inside a mode-0700 dir, deleted in `finally`; never argv, env or logs (the log is scanned, and the key would be redacted). | 46.9 s, ipsw max RSS 377 MB, key file removed, key never in the log |
| 4. unpack | Built-in streaming AppleArchive/PBZX reader (AA01 → LZMA blocks, ≤ 2×jobs blocks of ≤ 64 MiB in flight); writes only the pinned DMG member `AssetData/Restore/094-56039-099.dmg` (8,494,282,293 bytes). The encrypted archive is deleted after decrypt (`--keep-archive` keeps it); the decrypted AA01 after unpack. | 82.7 s, RSS 435 MB |
| 5. extract | Vendored 7-Zip 23.01 (`7zzs`, static) extracts only `…/iOS 26.5.simruntime/Contents/Resources/RuntimeRoot/*` from the LZFSE DMG's APFS volume; no FUSE, no mount. Then the DMG is deleted. | 286 s; 7-Zip max RSS 1.1 GB |
| 6. repair | 7-Zip refuses 4 relative links it deems "dangerous" and rewrites 178 absolute links as `<output dir>/target`. Root makes the refused links itself in its own copy from the text 7-Zip logs (no link followed on the way), and restores the absolute ones to Apple's exact link text. No manifest is needed for either; the check after it covers every link's text. | 4 made, 178 un-prefixed |
| 7. verify | Every entry against the pinned full manifest `0bd90aa9…` (non-Apple metadata: path, type, size, sha256, link text, exec bit): missing/extra/type/size/sha256/link mismatches must all be 0. SystemVersion must say 26.5/23F77, key binaries (Foundation, UIKitCore, libSystem, dyld_sim) must be arm64 Mach-O, and the census must show no non-arm64 thin or fat-without-arm64 binaries. | 727,770 entries (524,052 files, 317 symlinks, 203,401 dirs, 16,907,322,654 bytes), all 524,052 sha256 equal, 0 mismatches; Mach-O 5,311 thin arm64 + 3 fat-with-arm64, 0 other; 112 s |
| 8. seal | `base_layer.py make`: read-only tree (dirs 0555, files 0444/0555), `inventory.jsonl.xz`, `receipt.json` with a stat digest. The receipt's sha256 is the pin the recipe records. | `complete: true`; 196 s |
| 9. publish | Atomic `rename` of the staging dir into `runtimes/<key>/` (iOS 27.2: `runtimes/<key>.simruntime/Contents/Resources/`, see below) + `runtimes/<key>.setup.json` (provenance, no key) + logs; `work/` removed. | receipt `8c6c2498…` |

Total (MEASURED): 11.6 to 13.6 min across runs (including an interrupted download resumed mid-stream). Peak cache disk was
27.4 to 38.5 GB allocated, and max RSS was 3.66 GB (manifest + inventory in memory during verify/seal).

## Requirements

- Linux arm64 or x86_64, Python ≥ 3.12 (stdlib only), GNU `find`, outbound HTTPS to `gdmf.apple.com`,
  `updates.cdn-apple.com`, `github.com` and `www.7-zip.org` (the last two only when the tools are not vendored).
- Disk: about 40 GB free during setup (peaks MEASURED: 27.4 to 38.5 GB), then 17 GB for the runtime. Each stage checks
  free space first and refuses to leave less than `--min-free-gb` (default 10).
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

`$FROSTLINE_CACHE`, else on an installed kit `$FROSTLINE_STATE/cache` (default `~/.local/state/frostline/cache`; on
installed boxes the sealed runtime lives in the root-owned shared store mounted read-only into each account's device
namespace), else `$XDG_CACHE_HOME/frostline`, else `~/.cache/frostline`; or `--cache-dir`. After sealing, the launch
inputs are derived from the layer. On an installed box only the installer writes them (`sudo bash
/opt/frostline/install/install.sh --yes`, plus `--xctest-platform DIR` for XCTest; see `TESTING.md`), and
`frostline setup --derive` run by an account is refused. One `flock` per cache.

```
runtimes/ios-26.5-23F77-arm64/{RuntimeRoot/, inventory.jsonl.xz, receipt.json}   sealed base layer (read-only)
runtimes/ios-27.2-24B8117-arm64.simruntime/Contents/Resources/{RuntimeRoot/, ...} the same for a runtime whose libraries exist only in
                                                                                  Apple's prebuilt cache: its dyld finds a program there
                                                                                  only below Apple's own folder names
runtimes/ios-26.5-23F77-arm64.setup.json                                          provenance, receipt sha256, timings, checks
runtimes/ios-26.5-23F77-arm64.setup-logs/{decrypt,extract}.log                    capped tool logs
tools/ipsw/<version>-<platform>/ipsw                                              cached legacy AEA helper
tools/<tool>-<version>-<platform>/                                                other fetched tools
work/ios-26.5-23F77-arm64/                                                        only while running (resume state)
```

Resume is per stage: `work/<key>/state.json` records `download → decrypt → unpack → extract → verify`, and rerunning
`frostline setup` continues from the last completed stage. An already published runtime is re-verified and reused
unless you pass `--force`.

**A cache another account can change is refused.** Before every route that writes the cache, setup checks these, with
one `lstat` each and no tree walk:
- the cache root;
- every folder above it;
- `runtimes/`, `work/` and `tools/`;
- each entry directly in those three (a layer's top folder, a work or staging folder, a tool's folder).

Each must be yours or root's and writable by no other account. A sticky parent such as `/tmp` and your own private group
count as no other account. The root must be a real folder, not a link. `runtimes/`, `work/` and `tools/` must be
folders.

Setup does not repair a refused cache. What another account could write may already have been changed, and the receipts
that would show it are in the same folders. Remove it (`rm -rf` the folder named) or pass `--cache-dir` with a new
folder only you can write. `--force` is not enough: it starts the layer again but reuses a download in `work/` that the
state file there says was verified.

Setup itself never makes a folder the check would refuse: its umask has no group or other write.

The check has two limits:
- **Group members:** a group's members are read with `getpwall` and `/etc/group`, so a member known only to a directory
  service (LDAP, SSSD) that does not list it is not seen.
- **File systems without extended attributes:** on a file system where `listxattr` fails, the folder cannot be checked
  for an access list, and setup refuses it.

## Download without a manifest

A kit without `stack/setup/manifests/` (its runtime descriptor still names the download) takes the DMG route: the archive
is downloaded and must match its pinned sha256 before the DMG is renamed into `work/<key>/`. Then:

1. 7-Zip extracts the RuntimeRoot from the DMG into a fresh folder of its own, `runtimes/.unverified-XXXX/volume/`
   (`mkdtemp`: mode 0700, the account that runs setup), beside the staging folder. `runtimes/` has no group or other
   write (setup strips it at the start of every run), so no other account can swap the tree between the check and the
   rename, and the rename stays on one file system. 7-Zip runs as that account, with the same flags as every route, and
   is stopped if it runs or writes far past the pinned runtime (about 80 minutes and 1.5 times the runtime's size plus
   1 GiB; the measured extract is under 5 minutes).
2. In that folder, the links 7-Zip refused are made from its log and its absolute links are given Apple's text back, as on
   every 7-Zip route, and any entry 7-Zip left without owner read is given it.
3. The fingerprint is checked there: `inspect_import`, the check of an import (every entry owned by the account that runs
   setup, with no extended attribute beyond an ACL or an SELinux label, only folders, files and links, SystemVersion,
   arm64 Mach-O, and the inventory digest equal to `pins.base_layer.inventory_sha256`).
4. Only a match is renamed to `runtimes/.staging-<key>/RuntimeRoot` (mode 0700) and sealed. The seal walks the tree's
   metadata and reuses the check's file hashes, so the runtime is read once; only a run resumed at the seal reads every
   file again. The folder is removed either way, so a mismatch leaves no tree, and setup says
   "the downloaded runtime's fingerprint check failed, nothing was installed". A folder left by a killed run is removed
   at the start of the next one.

The owner check stays: what 7-Zip writes is owned by the account that runs it, which is the account that runs setup, so
the check holds for a genuine download and refuses an entry of any other owner. Setup prints which route ran, for
example `runtime: downloaded, extracted with 7-Zip, verified by fingerprint 52e92045…`, or for a kit with a layout
`runtime: downloaded, unpacked by the pinned APFS layout, every file checked against the pinned manifest`.
`--export`/`--import` and `--import-image` need the manifest and refuse in such a kit.

## Using an existing runtime (`--import-from`)

On an installed box the runtime is in the shared store, which the installer writes:
`sudo bash install.sh --yes --import-from SOURCE` (MEASURED 2026-12-02, on a kit before 4.38.11, from the runtime `.dmg`, Apple's domains unreachable:
every file matched, the shared-cache builder was kept, 15m 41s on a 4-vCPU VM).

The source can be a `RuntimeRoot`, an `iOS 26.5.simruntime` bundle, a directory containing one, or Apple's runtime
`.dmg`, or the folder `xcodebuild -exportPath` writes (its large `.dmg` is found). Root never parses a `.dmg` you name: 7-Zip unpacks it as `frostline-extract`, a system account with no login
that the installer creates, in process and network namespaces of its own, and root copies what it wrote into files of
its own before using any. The file must be readable by every account (`chmod a+r`). The installer warns when an account
other than root and you can change the file or a folder above it. On a Mac, `xcodebuild -downloadPlatform iOS
-buildVersion 23F77 -architectureVariant arm64 -exportPath DIR` downloads it; with Xcode 26.4 and later it writes a
`*.exportedBundle` folder; pass the folder or the large `.dmg` in its `Restore/` folder. Take the Apple silicon (`arm64`)
variant: the universal one has other bytes (MEASURED 2026-12-06, on a kit before 4.38.32, on a hosted Mac: the same 727,770 paths, 22.8 GB instead of 16.9 GB),
so its fingerprint differs. A tree is copied (`cp -a --reflink=auto`); a copy made on a Mac must be made as root
(`sudo tar`, docs/install.md "Bring your own runtime"): without root, a hosted Mac's tar held 81,173 of the 727,770 entries.

Every import is checked with no manifest, in every kit (`inspect_import`):
- structure: SystemVersion 26.5 (23F77), every Mach-O arm64 (the key binaries thin arm64), only folders, files and links;
- the fingerprint: the tree's canonical base-layer inventory (path, kind, executable bit, size and sha256 of every entry,
  every link's text; no mtime, owner or link count) must have the digest the runtime descriptor pins
  (`pins.base_layer.inventory_sha256`, `52e92045…`). It is the digest `kit_verify` already checks on every `up`, so the
  sealed import is the runtime every kit is tested with.
- what it cannot say: which file differs, when one does (the kit has no hash of Apple's files to compare with), and anything about
  Apple's signature. The kit still names runtime paths with their sizes, modes and times, and 302 single file-identity hashes
  of 55 Apple files, in text or as raw bytes (`canon/stack/kit/import_only_allow.json`); docs/install.md lists the rest of what
  it holds of Apple's.
- the iOS 27.2 runtime pins its fingerprint too, and both kits can check and lay it down. Its libraries are no files: setup
  looks at the UUID of the library cache it brings instead. `frostline setup --runtime 27.2` sets it up beside iOS 26.5; it is early, and
  `setup --list` says so. (`kit_variant.py` drops a descriptor that pins no fingerprint from the import-only kit.)
The runtime's shared-cache builder and order files, taken from the `.dmg` or from beside a `.simruntime`'s RuntimeRoot,
are checked by one pinned digest (`pins.runtime_tools.sha256`). `--export`/`--import` and `--import-image` rebuild the
runtime from the pinned manifest, so they work with the download kit only.

MEASURED (before the fingerprint check): importing a Mac-copied runtime made without root took 13.7 min under contention;
it lacked 30 empty directories (including `private/var`, unreadable on the Mac), which the manifest used to supply. The
fingerprint check refuses such a copy, so make it as root.

## Moving a prepared runtime (`--export` / `--import`)

`frostline setup --export FILE` writes this machine's sealed runtime to one zstd file (`-` = stdout).
`frostline setup --import FILE` (`-` = stdin) sets up another machine from it, with no download:

    ssh built-host 'frostline setup --export -' | frostline setup --import -

On an installed box the runtime is root's, in the shared store every account reads, so the installer takes the file:
`sudo bash ./install-RELEASE.sh --yes --import FILE`. The account's own `frostline setup` refuses there and names
that command, since it cannot write the store, and before the store has a runtime its copy would be one that nothing
reads (MEASURED 2026-12-14, on a kit before 4.38.43, on a hosted CI runner: the installer then downloaded the runtime again). Root's store build runs zstd
over the file as the extractor account, as it runs 7-Zip over an imported `.dmg`. An installed runtime makes
`--import` a no-op, as with `--import-from`, so an update can pass the same flag again.

The file holds bytes only: the RuntimeRoot files in the pinned manifest's order, then the three runtime tools. The
pinned original builder is rebuilt from the retargeted copy and checked against the manifest. Everything else comes
from the importer's own pinned manifest: which entries exist, their types, sizes, modes, mtimes, link texts and sha256.
The import streams each file through the same unpacker as a download, hashes it against the pin while writing it, and
stops at the first mismatch. Then it seals the tree on this machine (a new receipt, since the stat digest holds this
disk's inode numbers) and rebuilds the runtime tools. After that come the steps a download runs: derive, base-layer
verify (which records custody), and the Settings prewarm. Host-bound state is never imported: custody, the verify
cache, verdicts, resource views, the shared cache, order records and machine.json. A flipped byte, a truncated file,
trailing bytes or another build's header are refused before anything is published.

MEASURED by 2026-11-11, on a kit before 4.34, fresh 4-vCPU VMs, StandardSSD: export 150 s, 8.56 GB. Import 547.9 s in total, of which 283 s is the unpack
(disk-bound). A tampered stream was refused in 8.8 s.

## A read-only runtime image (`--export-image`)

For CI hosts with little disk, `frostline setup --export-image FILE` writes this machine's sealed RuntimeRoot as a squashfs
image with pinned `mksquashfs` flags (needs `squashfs-tools`). The image is reproducible: two hosts build the same bytes, and
the kit pins its sha256 and size in `canon/stack/setup/images.json` (a hash of a file built from Apple's files, not Apple
data). On the CI host, the hidden `--import-image FILE|-` hands the bytes to the kit's root mount helper, which keeps the file
only if it matches the pin and mounts it read-only (`loop,ro,nodev,nosuid`) as the runtime layer. Nothing is unpacked:
8.65 GB on disk instead of about 19.4 GB, mounted in 0.05 s (MEASURED 2026-11-10, on a kit before 4.34, fresh 4-vCPU VMs).

What differs on an image host: the image carries no runtime tools, so the simulator shared cache is not built and launches
run without it (the runtime descriptors' `dyld_cache` note); the launch disk floor drops from 10 GB to
1 GB (`--min-free-gb 1`); host-bound records (custody, resource views, verdicts) are made again on first use.

## Downloaded vs the Mac-copied runtime (MEASURED)

Comparing a downloaded setup against a Mac-copied `RuntimeRoot`:

- 524,052 files, 317 symlinks and 16,907,322,654 bytes on both sides;
- 0 type, size, symlink-text or exec-bit differences;
- all 3,005 sampled sha256 equal (including SystemVersion `9c44df04…`, dyld_sim, libSystem, Foundation and UIKitCore);
- the only difference: 30 empty directories present only in the download (in the manifest; the Mac copy omitted them).

Setup's own verify also matched all 524,052 files against the pinned manifest.

## Runtime base layer

The kit build's inputs file names the layer: its `runtime` key is the `RuntimeRoot` `frostline setup` made.
`seal.py seal --inputs FILE` records it as `runtime_base` in the recipe: receipt pin, build, counts, inventory sha256, stat digest
and the setup provenance sha256. `launch.py` passes `--runtime-base-layer` for every `frostline up APP` launch.

The resource view never serves the layer's `private/var`: that is the simulator's per-device data area. A launch-time
cache (`$FROSTLINE_STATE/protected/layercache`, variant `nolc` turns it off) keys the full verify and the view plan by a
metadata fingerprint of every layer entry.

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
  `opt-in` sits between them: the runtime pins its fingerprint and the kit can make its launch inputs, so
  `frostline setup --runtime VERSION` sets it up beside the default runtime (next section). It is never the default.

Then add the build's full manifest (made once from a verified tree, for example a first `--import-from`) to
`stack/setup/manifests/`. A partial runtime is set up only on request (`frostline setup --runtime KEY`) and is listed by
`--status` only once installed. Validate with `python3 canon/stack/runtimes/runtime_descriptor.py validate --key KEY`.

## A second iOS beside the default (`setup --runtime VERSION`)

`frostline setup --runtime 27.2` sets up a runtime whose status is `opt-in`, beside the one that every install has. The version, the build and
the setup key all name it; a name that matches none is refused with the ones the kit knows. `frostline up --runtime 27.2` starts a phone on it.
Such a runtime is early: what does not work on it yet is in [docs/compatibility.md](../../docs/compatibility.md#ios-272-early).

- **Room.** Setup says how much disk the runtime takes before it asks for the first byte, and refuses when that is not there: for iOS 27.2
  about 23 GB (MEASURED on ext4: 20.6 GB for Apple's files, then up to 2.1 GB for the view that a first start makes). Apple's disk image of
  8.3 GB lies beside the files until they are unpacked, so 29 GB are needed for a while, and 10 GB stay free.
- **On an installed machine** the runtime goes into the shared store, which only root writes. `setup --runtime` prints the one command:
  `sudo bash /opt/frostline/install/install.sh --runtime 27.2`. This mode lays the runtime down, makes its launch inputs and shows them to
  every account. It unpacks no kit, restarts no core, and phones that are up stay up. Beside `--runtime` only `--remove`, `--yes`, `--import-from`,
  `--force`, `--no-prewarm`, `--user` and `--prefix` are taken; every other option and the default iOS are refused before anything is written.
- **Its first start** is made by setup, as the default's is: Settings on that iOS, once a kit. It runs beside phones that are up, on
  a device that only Frostline uses, and it is left out while less than 3.5 GB of memory is free. Without it the first `up --runtime` does that work, and later ones keep doing a part of it: `up` keeps
  the list of iOS's own apps only from a phone without saved app data.
- **Its next starts.** The phone that is kept ready after `down` runs the iOS of the phone before it, so the next `up` of that iOS takes it, as it
  does with the default one. An `up` that names another iOS than the phone at rest starts from nothing and says so.
  It has the type of the phone before it as well: after an iPhone Air an iPhone Air is ready, and an `up` that asks for another type says so and
  starts from nothing.
- **An iOS for one phone alone.** Apple gives the folding iPhone a build of its own (24B91016s), which calls itself iOS 27.2 as the ordinary one does
  and admits no other phone. Its name here is `27.2-duo`: `frostline setup --runtime 27.2-duo`, then `frostline up --device-type iphone-duo --runtime 27.2-duo`.
  Its descriptor's `runtime.phones` says so (`only`, and `not` in the ordinary 27.2's), and a phone and an iOS that do not fit are refused before anything
  starts, with the command that does fit.
- **After an update** its launch inputs and its first start are made again by the update itself. When one of them fails, the update goes on,
  names the runtime that does not start yet, and gives the command.
- **Cut off.** The next step of every failure names the same runtime again (`step_beside`). A download has a checkpoint every 20 seconds and
  one when it stops (frostline_stream.py); one that does not lead to the end is dropped, and the next run begins anew.
- **Taking it off** (`--remove`, on an installed machine `install.sh --runtime 27.2 --remove`). First the devices: one that rests on that iOS after a
  `down` is ended, one that somebody uses refuses (exit 3) and names the account, and devices on another iOS are not touched. Then its name
  leaves machine.json, so no `up` starts on it any more, and every account gets the new machine.json at once: new phones on iOS 26.5 start
  through all of it. A machine.json that cannot be written ends the removal here, with nothing taken away. After that its folder is renamed and
  removed, with the launch inputs, the views that show it and what a cut-off download left. Ctrl-C in the middle names the same command
  again, which finishes it. Apps and their saved data stay, those of phones on iOS 27.2 too.
- **Saved data.** The home of an app is `appdata/DEVICE/BUNDLE` for the default iOS and `appdata/DEVICE.ios-27.2/BUNDLE` for this one (a device's
  name has no dot). The newer iOS writes the keychain in a form that the older one does not read, so neither gets the other's.

In machine.json the runtime is `runtimes.KEY`; the top level stays the default's.

## Licensing (INFERRED)

Anonymous access is not a license grant. Apple's Xcode and SDK agreement limits simulator use to Apple-branded
hardware. Each user downloads their own copy; Frostline ships no part of the runtime and no Apple keys. Legal review is pending.

## Sandboxed code mode and restricted SSH keys

An enabled `frostline run` lets a Frostline-only SSH key execute JavaScript or TypeScript and use the member's typed device operations. The worker requires a systemd user manager with cgroup v2 memory, pids and CPU delegation. On a server, enable the user manager with `loginctl enable-linger USER`.

Code mode requires Linux 6.7 or newer with Landlock ABI 4 (enabled in the stock Ubuntu 24.04 kernel) and a systemd user manager with delegated cgroup v2 CPU, memory and task controllers. It needs no user namespace and no AppArmor profile: the worker contains itself with Landlock, seccomp and no_new_privs, so the Ubuntu 24.04 restriction on unprivileged user namespaces does not affect it. To check a member account, run `frostline doctor` as that member: the `code mode sandbox` row starts the contained worker as the member and names the fix when it cannot.

Code mode is on by default on every installation, team or single-owner, as long as the verified worker can run. An administrator turns it off with `--no-code-mode` at install or by writing `off` to `/etc/frostline/run`; writing `on goru` there turns it on explicitly. Use `frostline run -` to keep script text out of the command line.

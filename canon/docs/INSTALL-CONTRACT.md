# Frostline install contract: what `add` and `up` need from an app bundle

This document is for the build stream, which builds iOS-simulator `.app` bundles on Linux without Xcode. It covers what `frostline app add` and `frostline up` require of a bundle, what they register, and what they compute at `add`, at first launch or in a background pass. It closes with the build-side hints that could be added safely. It was written from the source code only. Nothing was run. The rule it serves: Frostline is judged on Xcode-built apps, so every build-side hint must stay optional. An app must run the same way with every hint deleted.

Code read:

- HEAD `c85d4a39d444c5c45ebbcbcc032966b7b0a1b455`: worktree `l4t40`, canon4.20 plus lab 4 patches up to L4-0138. Section 4 was added at `448edf2`, two commits later. Those commits change no install-relevant code: they add the AX lookup cache (L4-0139) and a scoreboard build variant, and `frostline.py` and `readahead.py` are unchanged. `run.py` line numbers in this document are at `c85d4a3`; at `448edf2`, add 2 to lines after 955 and 21 to lines after 2540.
- origin/main `2de33affd027049f65ff746b44abeb251a5db8e4`: canon4.21.

The install path is identical in both versions for `stage_app`, `cmd_add`, `frostline_human.py`, how `run.py` stages the app and registers it with LaunchServices, `app_groups.m`, `ls_register.m` and the Darling csops patches. Where they differ, the statement is tagged **[HEAD]** or **[main]** (see section 6).

Legend: **M** = read from the code at the cited location. **I** = inferred, not read directly. Paths:

- `STATE` = `$FROSTLINE_STATE` (installed default `/var/lib/frostline`).
- `PROT` = `STATE/protected`, the protected state root (`frostline_config.py`: `cfg.protected`).
- `AGENT` = `STATE/frostline-agent`.
- `KIT` = `$FROSTLINE_HOME`.

Short file names used below:

- `fl` = `canon/stack/tools/frostline.py`
- `flh` = `canon/stack/tools/frostline_human.py`
- `launch` = `canon/stack/runner/launch.py`
- `run.py` = `runtime/demoapp-launch/run.py`, the runner, generated as-is by `canon/stack/runner/gen_runner.py`
- `ra` = `canon/stack/tools/readahead.py`
- `Dnn` = `canon/darling/series/*-Dnn-*.patch`

## 0. The pipeline in one view

1. **`frostline app add SRC`** (`fl:cmd_add`, `flh:add_app`)
   - Unpacks SRC: a `.app`, a folder holding exactly one `.app`, an Xcode archive (`*.xcarchive`: the one `.app` in its `Products/Applications`), or a zip/tar holding one, such as an `.ipa` (`flh:unpack_source`).
   - Makes a device build a simulator build (1f), checks it (`flh:check_build`) and moves it to `STATE/apps/<Name>.app`.
   - Records the build it came from (`{sig, copy, at}`) in the state store (table `app_records`; before alpha-4.39 a `<Name>.source.json` file).
   - Unless `--no-warm` is given, runs a traced warm-up `up`, takes a screenshot and runs `down`. Then one more launch records the first-touch order (`fl:_prewarm_order`).
   - If the app needs the hosted services, queues a LaunchServices prep in the background (`fl:_bg_ls_queue`). M
2. **`frostline up NAME|PATH`** (`fl:cmd_up`)
   - Resolves the name (`flh:resolve_app`) and starts the readahead replay or trace (`fl:readahead_start`).
   - Stages the bundle: hashes every entry, writes a receipt and copies it to `STATE/frostline-apps/<bid>-<digest12>/` (`fl:stage_app`).
   - `launch.py` then decides the variant tokens (services, share group, LaunchServices, WebKit bridge, app groups, shared cache).
   - The runner verifies the staged copy against the receipt (`run.py:verify_app`) and builds a fresh prefix with an empty data home. It loads or seeds the LaunchServices stores, registers the app, compiles or replays the provider helpers and admits the shared cache. DisplayHost then spawns the app from the staged path. M
   - After first UI: the order-record check (`fl:_order_check_spawn`) and the lazy shared-cache build (`fl:_cache_lazy`). M

## 1. What `add` and `up` require of a bundle

### 1a. Bundle shape and Info.plist keys

| field | who reads it | where stored | required or derivable | code |
|---|---|---|---|---|
| A directory named `*.app` (or an archive or folder holding exactly one) | `add` (`unpack_source`); `up --app PATH` (`stage_app`: must be a dir with suffix `.app`) | - | **required**. Several `.app`s at the shallowest depth of an archive: refused ("holds N apps"). | M `flh:158-201`, `fl:782` |
| `Info.plist` at the bundle root, XML or binary | `add`, `up`, runner, `ls_register`, D80 | copied with the bundle | **required** | M `flh:92`, `fl:784` |
| `CFBundleIdentifier` | `add` (check), `up` (staging dir name, receipt), `run.py` (receipt, LaunchServices key), `ls_register` (registration), observer env `LINUX_DISPLAY_APP_BUNDLE_ID`, learned-services key, D80 default entitlements | receipt `bundle_id` | **required**. Missing: `add` fails "doesn't look like a complete app", `up` fails `usage`. D80 also needs it to match `[A-Za-z0-9.-]+`, else the app gets no default entitlements. | M `flh:204-208`, `fl:785-787`, `run.py:605-617`, D80 `cs_bundle_id_ok` |
| `CFBundleExecutable`, naming an existing file in the bundle root | same as above, plus `APP_MATCH` and the LaunchServices app-store key (stat of the file) | receipt `executable` | **required** (`is_file()`). D80 requires the running executable's file name to equal it. | M `flh:206`, `fl:786`, `fl:2157`, `run.py:538-543`, D80 |
| `CFBundleSupportedPlatforms` | `add` only | receipt `platforms` | optional. If it lists `iPhoneOS` and not `iPhoneSimulator`, `add` converts the bundle as a device build (1f). Any other list without `iPhoneSimulator` is refused ("built for WatchOS, not iOS"). `up --app PATH` stages through the same check. | M `flh:209-213`, `fl:815` |
| `CFBundleShortVersionString` | `add` / `apps` / receipt | receipt `version` | optional, display only | M `flh:97`, `fl:814` |
| `MinimumOSVersion` | `stage_app` | receipt `minimum_os` | optional. Recorded only; `add` checks the executable's LC_BUILD_VERSION minos instead (1b). | M `fl:814` |
| `CFBundleDisplayName`, `CFBundleName` | `apps`, `resolve_app` (lookup by display name) | - | optional | M `flh:98`, `flh:136-140` |
| `AppIdentifierPrefix` (Info.plist string ending in `.`) | D80 default entitlements | - | optional. Becomes the prefix of `application-identifier` in the default set. | M D80 `cs_default_entitlements` |
| `CFBundleIcons~iphone` / `CFBundleIcons` -> `CFBundlePrimaryIcon.CFBundleIconFiles` | DisplayHost notification banner | - | optional (banner icon) | M `runtime/arm-display/notification_settings.m:415-430` |
| `PlugIns/*.appex/Info.plist` `NSExtension.NSExtensionPointIdentifier` | `launch:app_services_need`, `fl:_app_needs_services` | - | optional. `com.apple.fileprovider-nonui` turns the hosted services on for this app. | M `launch:702-716`, `fl:5032-5044` |
| `main.jsbundle` at the bundle root | `stage_app` | receipt `embedded_js_bundle` | optional. **[main]**: marks the app as React Native for readiness (keeps the 60 s `ui-ready` grace; no "settled" early ready). | M `fl:816`; main `ReadyWatch.__init__` |
| `UIDeviceFamily`, `CFBundleURLTypes`, `UIRequiredDeviceCapabilities`, `CFBundleLocalizations`, `UILaunchScreen`, scene manifest | **not read by Frostline code**. The genuine lsd reads the bundle at registration ("URL schemes, document types ... is what LaunchServices itself reads", `ls_register.m:5-7`), and UIKit reads it at run time. | - | not checked. The screen is always 402x874 points (`fl:112`, iPhone 17 corner radius `launch:151`). | M (absence: grep over `canon/stack` and `runtime/`) |

### 1b. The executable and Mach-O checks

| field | who reads it | where stored | required or derivable | code |
|---|---|---|---|---|
| Arch and platform of the main executable | **No Python check.** (The diagnostic gdb route's `macho_entry_site` left `run.py` with its `--hid-client-four-site-trace` option.) | - | arm64 is needed by the loader (I: mldr/dyld_sim; not read) | - |
| `LC_BUILD_VERSION` minos and sdk of the main executable (thin arm64, or the arm64 slice of a fat file) | `add` (`appstore.checkTarget`) against `machine.json` `generation.runtime_version` | - | An iOS or iOS-simulator minos above the runtime's version is refused ("built for iOS 27.0 or later; this Frostline runs iOS 26.5", next: lower IPHONEOS_DEPLOYMENT_TARGET), since dyld would not load it. No command, another platform, or a state with no `machine.json` refuses nothing. | M `canon/go/adapters/appstore/target.go` |
| `LC_BUILD_VERSION` platform | Darling `proc_info` `PROC_PIDPLATFORMINFO` (D73), read from the executable's host path, thin arm64 or the arm64 slice of a fat file. Without the command it answers ENOTSUP, and `containermanagerd` then refused the client as NOT_CODESIGNED (measured for lsd). | - | **needed in practice**: platform 7 (iOS simulator). I: an app without it fails its container lookups the way lsd did. A device build's platform 2 makes dyld refuse the executable (M, 1f); `add` retags it. | M D73 header comment and hunk at `cmd == 0x32` |
| Load commands of the main executable, `*.dylib` beside it (Xcode `*.debug.dylib`), `Frameworks/*.framework/*`, `Frameworks/*.dylib` | `launch:app_links_webkit`: LC_LOAD/WEAK/REEXPORT/LAZY/UPWARD dylib names. Fat files: the arm64 slice (cputype `0x0100000c`). Non-MH_MAGIC_64 files and files under 4 KiB are skipped. | - | optional. Linking `WebKit.framework` turns on the WebKit bridge. Linking `SafariServices`/`AuthenticationServices` turns on the bridge for view services. | M `launch:719-763`, `launch:520-528` |
| Embedded frameworks and dylibs | dyld_sim loads them **from disk**. The local shared cache holds only runtime view images and three host-support libraries. | the staged copy | part of the bundle | M `ui-runtime-inputs/dyld_cache.py:1-18`, `_input_tree` |

### 1c. Signature and entitlements

The bundle is **never signature-checked**. Nothing in `add`, `up`, `launch.py` or `run.py` verifies a code signature. Code-signing state reaches the guest only through Darling's `csops`, which reads the executable on each call. M (D69, D73, D80, D116)

| field | who computes it | where stored | required or derivable | code |
|---|---|---|---|---|
| `CS_OPS_STATUS` | csops, per call | executable bytes | Always `CS_VALID`. Plus `CS_SIGNED` when a CodeDirectory (slot 0, `0xfade0c02`) exists, plus the CodeDirectory flags `& 0x33f02` (ADHOC, RUNTIME, ...), plus `CS_PLATFORM_BINARY` when the CodeDirectory names a platform. An **unsigned** app reports no `CS_SIGNED`. | M D73 hunk "L2-LS-0005" |
| `CS_OPS_IDENTITY` | csops | executable | the CodeDirectory identifier. Unsigned: an all-zero answer, so no signing identifier. I: tccd/pasted then cannot identify the app (D69 says pasted treats an unidentified reader as a cross-app paste). | M D69 header and `cs_identity` comment |
| `CS_OPS_CDHASH` | csops | executable | from the CodeDirectory. No signature: EINVAL. | M D73 |
| Entitlements, XML (`CS_OPS_ENTITLEMENTS_BLOB`, op 7) | csops, sources in this order: **(1)** the Mach-O section `__TEXT,__entitlements` (XML plist, served as-is); **(2)** code-signature slot 5 (`0xfade7171`); **(3)** the **default set**, only when the process is the `CFBundleExecutable` of a `.app`/`.appex`: `application-identifier = [AppIdentifierPrefix]CFBundleIdentifier`, `keychain-access-groups = [that]`; **(4)** none (8 zero bytes). | executable / Info.plist | optional, derivable (the default set) | M D69, D80, D116 `sys_csops` |
| Entitlements, DER (`CS_OPS_DER_ENTITLEMENTS_BLOB`, op 16) | csops: (1) the section, DER-encoded from its XML (real, date and CDATA values are not encodable: EINVAL); (2) slot 7 (`0xfade7172`) as-is; (3) slot 5, DER-encoded; (4) the default set, DER-encoded | same | same | M D116 |
| `__TEXT,__ents_der` section | **not read** (no occurrence in any patch) | - | ignored | M (grep) |
| `com.apple.security.application-groups` | `app_groups.m` constructor in the observer dylib inside the app process, via csops op 7 | - | optional. The listed groups are created before app code runs (section 1e). | M `runtime/linux-ui-observer/app_groups.m:85-123` |
| `application-identifier`, `keychain-access-groups` | the genuine simulator `securityd` (hosted, `--securityd-daemon`) | keychain in `/Users/runner/Library/Keychains` | derivable (default set). Without either, securityd refused the client (Element X measured). | M D80/D116 comments, `run.py:1723-1735` |
| `get-task-allow` | **not referenced** anywhere in Frostline code or patches | - | ignored | M (grep) |

Consequences for the build stream:

- An app with no entitlements anywhere gets the Xcode-like default set. M
- An app with an ad-hoc signature that carries an entitlements slot gets **exactly** that slot, even if it is nearly empty. The default set does not apply then. M D80: "anything that carries entitlements ... gets exactly them".
- Xcode simulator builds carry the XML in `__TEXT,__entitlements`. I (stated in the D69/D80 comments, not checked against Xcode here). That section wins over any signature slot.

### 1d. Embedded content, file system and modes

| field | who reads it | where stored | required or derivable | code |
|---|---|---|---|---|
| Every entry: regular file, directory or symlink | `stage_app` inventories each one (path, mode, bytes, sha256, symlink target). Any other type (fifo, socket, device) fails `up`. | `frostline-apps/<bid>-<d12>/receipt.json` | **required**: only these three types | M `fl:793-813` |
| `._*`, `.DS_Store` | dropped by `add` (all routes) and by `stage_app` | - | ignored | M `flh:174,185`, `fl:794` |
| Symlink targets | `run.py:verify_app`: every entry must resolve **inside** the bundle | - | **required**. An escaping or absolute-outside link fails the launch ("app symlink escapes"). | M `run.py:142` |
| Modes | copied with `copy2`. `stage_app` asserts them after the copy; `verify_app` asserts them before and after the run. | receipt `mode` | required to stay unchanged | M `fl:829-831`, `run.py:141`, `run.py:3600-3601` |
| Bundle bytes at run time | the app runs from the staged copy (`--software-display`: `app_copy = app`). Landlock denies writes to it. | `STATE/frostline-apps/.../expanded/<Name>.app` | read-only | M `run.py:1538-1546`, `launch:845` |
| `PlugIns/*.appex`, `Extensions/*.appex` | `ls_register`: registered under `_LSBundlePlugins` (Info.plist + `Path` + `PluginOwnerBundleID`). `extension_registry.m`: the in-process NSExtension registry (STOPGAP: matches are logged, empty arrays returned). | LaunchServices store; `$TMPDIR/frostline-extension-registry.json` | optional | M `ls_register.m:292-314`, `extension_registry.m:1-23` |
| `Watch/`, nested `.app`s | **no code reads them**. Copied with the bundle. When an archive is unpacked, only the shallowest `.app` is selected. | copied | ignored | M (grep), `flh:191-201` |

### 1e. App group container

| field | who computes it | where stored | required or derivable | code |
|---|---|---|---|---|
| Group container path | `app_groups.m` replaces `-[NSFileManager containerURLForSecurityApplicationGroupIdentifier:]` (plus a dyld interpose that never ran) | `$HOME/Library/Group Containers/<id>` = `<prefix>/Users/runner/Library/Group Containers/<id>`, with `Library`, `Library/Caches`, `Library/Preferences` | derivable. Created on first ask for **any** id, entitled or not (logged `entitled=0/1`). Ids that are empty, contain `/`, equal `.` or `..`, or exceed 255 bytes fall through to the genuine call. | M `app_groups.m:28-66` |
| Pre-created entitled groups | the same dylib's constructor, from csops entitlements | the same, plus `.com.apple.mobile_container_manager.metadata.plist` (`MCMMetadataIdentifier`, ContentClass 7, a random UUID) | derivable | M `app_groups.m:105-123` |
| On or off | on for every `--app` launch (`noappgroup` turns it off) | - | - | M `launch:431` |

### 1f. Device builds (`app add` of an .ipa, an .xcarchive or a device .app)

Frostline runs arm64 natively, so a device build's code runs as it is; only what its files say about the platform changes. A bundle
is a device build when its Info.plist lists `iPhoneOS` without `iPhoneSimulator`, or its executable's `LC_BUILD_VERSION` says
platform iOS (2) or it has `LC_VERSION_MIN_IPHONEOS`. `add` then rewrites it in the private staging folder, before `check_build`,
`checkTarget` and the signature check (`canon/go/adapters/appstore/device.go`, `devicemacho.go`, `adhoc.go`). A simulator build is
not touched (census of 67 apps, 12-11: the same verdicts and installed trees byte for byte). M

| step | what happens | why | code |
|---|---|---|---|
| Refusals, before anything changes | Any Mach-O with `LC_ENCRYPTION_INFO(_64)` `cryptid != 0`, in any image of a fat file and in `Watch/` and `_CodeSignature/` too: "is encrypted by the App Store (FairPlay)" (never decrypted). An image with no plain arm64 code: arm64e only, arm64_32, armv7: refused, naming the file. | an App Store download is encrypted for one device and account | `device.go`, `devicemacho.go` |
| Every Mach-O except `Watch/` (MH_EXECUTE, MH_DYLIB, MH_BUNDLE) | platform 2 becomes 7, minos and sdk kept; `LC_VERSION_MIN_IPHONEOS` becomes an `LC_BUILD_VERSION` (8 bytes from the header padding, refused when there is none); a fat file becomes its arm64 image | dyld refuses an iOS-platform image: plist rewritten, Mach-O not, the app exits with "Library not loaded: /usr/lib/libSystem.B.dylib" (M, lab 9, 12-11) | `devicemacho.go` |
| Signature | each changed image is signed again ad hoc (SHA-256 CodeDirectory 0x20400, empty requirements; the Info.plist hash for a bundle's executable). An app or extension executable keeps its entitlements that a developer can ask for (`application-identifier`, `keychain-access-groups`, app groups, `aps-environment`, `get-task-allow`, `com.apple.developer.*`); private ones are dropped | csops answers identity, CDHash and entitlements from these bytes (1c). Nothing checks signatures: a retagged image with its stale signature also ran (M). LaunchServices registers the kept entitlements, so a converted build with `aps-environment` registers for remote notifications (an 80-byte token) and one without it gets error 3000, as on a Mac simulator; `device push` delivers to both (M, lab, 12-12). rcodesign agrees with every digest the signature claims (`canon/valtools/census/adhoc_signature_check.py`) | `adhoc.go`, `device.go` |
| Info.plist of every bundle | `CFBundleSupportedPlatforms` → `iPhoneSimulator`, `DTPlatformName` → `iphonesimulator`, `DTSDKName` `iphoneos…` → `iphonesimulator…`; everything else kept (written as XML). Refused when the XML would be more than 8 times the file plus 4 KiB, or more than 1 MiB: a binary plist can reference one string thousands of times | M: the runtime reads none of them: a retagged app ran with `DTPlatformName iphoneos` and with `iPhoneOS` listed beside `iPhoneSimulator`. `add` itself reads `CFBundleSupportedPlatforms` | `device.go` |
| Removed | `embedded.mobileprovision`, `_CodeSignature/CodeResources` | device-only, and the resource seal no longer matches | `device.go` |
| After | `checkTarget` (1b) reads the retagged executable: a device build for a newer iOS than the runtime is refused as a simulator build is | - | `target.go` |

The `Watch/` folder (a watchOS companion) is left as it is: its arm64_32 code never runs in an iOS simulator. Its files are only
checked for App Store encryption.

Everything the conversion writes counts against the add's unpack budget, the same share and free-disk floor an archive's
entries count against (#1783 B2): each new file is charged as it is written, and the old file's size is given back after the
rename. A device build that would outgrow the box is refused as an archive that unpacks too large is.

## 2. What gets registered

| field | who computes it | where stored | required or derivable | code |
|---|---|---|---|---|
| The added copy | `add` (replaces an earlier one of the same name) | `STATE/apps/<Name>.app`. Name = `--name`, else the bundle's stem. | the source of truth for `up NAME` | M `flh:295-336` |
| Add identity | `add`: `source_sig` (a `.app`: tree of relpath, size, mtime_ns, mode, link; an archive: size, mtime and first/last MiB) and a digest of the copy's tree | state store, `app_records.source` `{sig, copy, at}` | derivable. When it matches and the copy is untouched, `add` returns `unchanged` (no copy, no warm-up), so the order records stay current. | M `flh:247-292`, `fl:5120-5144` |
| Saved launch recipe | `up`: variant, minutes, time zone. Never a diagnostic token (`frostline_human.DIAGNOSTIC_TOKENS` and `DIAGNOSTIC_PREFIXES`: probes, diagnostic modes, logs, captures, A/B arms, `pbrec`); a stored one is dropped on read and the next `up` writes the record back without it | state store, `app_records.launch` | optional | M `flh:217-224` |
| Name mapping | `up NAME` matches an exact name, then normalised name, display name or bundle id, then a unique substring; also `settings` | - | derived on each call | M `flh:120-142` |
| Staged input | every `up` (`stage_app`): receipt = kind, source path, app_name, bundle_id, executable, version, minimum_os, platforms, entries, embedded_js_bundle. Dir = sanitised bid + first 12 hex of sha256(receipt). An identical receipt reuses the dir; otherwise it is rebuilt. | `STATE/frostline-apps/<bid>-<d12>/{receipt.json, expanded/<Name>.app}`. **Never pruned** (no deleting code found). | derivable. `launch.py` and `run.py` assert the receipt sha256. | M `fl:775-838`, `launch:603-605`, `run.py:1466-1478` |
| LaunchServices registration | `frostline-lsregister` (a provider helper with its own `__TEXT,__entitlements`), spawned by DisplayHost: `registerApplicationDictionary` with `ApplicationType=User`, `CFBundleIdentifier`, `Path=/Volumes/SystemRoot<staged path>`, `IsContainerized=NO`, `SignerIdentity="Apple Development"`, `CodeInfoIdentifier=bid`, `_LSBundlePlugins`. The app waits for `frames/lsregister.ready` for up to 30 s (120 s on a seed launch), retried once. On a seed launch (generation 1, `--keep-wait=60`) the helper stamps `frames/lsd-booted` once lsd has booted, waits up to 60 s for `frames/lsd-system.kept`, stamps `frames/lsd-registering`, then registers. | inside lsd's store | derivable. Runs whenever the `lsd` token is set: the default generic route (C72: share group plus the LaunchServices half) and the services route. `nolsd`/`noshare`/`noservices` turn it off. | M `launch:242-251`, `launch:444-446,488-499`, `run.py:2557-2600`, `ls_register.m:316-383` |
| LaunchServices system store (once per runtime) | the first launch with `lsd` seeds it (~3 min). It holds no app registration: it is copied after the helper's `lsd-booted` stamp once the store was unchanged for 1.5 s, before any bundle is registered (no `lsd-registering`, no `lsregister.ready`, checked before and after the copy) and before the app's first bound; then the runner writes `frames/lsd-system.kept` on every path. Nothing is kept when store files were there before the device started, when a restore of saved app data into the device was tried (restored or skipped) or any name is in lsd's folder as generation 1 starts (the restore itself writes by descriptor and refuses a name behind a link that leads out of the home, such as `Users/runner/var`), when no registration helper runs, when a later generation started first, or when lsd's store was not stable in time. A helper that cannot make its `lsd-registering` stamp registers nothing and writes `lsregister.ready` with `failed=N`. | `PROT/lsd-store/<key24>/{*.csstore, complete.json}`. key = sha256(base-layer receipt, `LSD_SCAN_EPOCH`, schema `lsd-system-store/4`, stable SIMULATOR_ROOT, runtime version/build). | derivable | M `run.py:2173-2233` |
| Kept registration per app | after this launch's registration (`failed=0`) plus 1.5 s of stable store files | `PROT/lsd-store/app-<key24>/`. key = sha256(schema `lsd-app-store/1`, store key, **resolved staged app path**, sha256(Info.plist), executable **(size, mtime_ns, inode)**). | derivable. A hit skips the helper and its wait. | M `run.py:536-591`, `run.py:2235-2248` |
| LaunchServices prep queue (apps needing services) | `add` (and `add` of an unchanged build), drained by the background job on device `bgcache`/`bgls` | `AGENT/lsprep-pending.json`, `AGENT/lsprep.log` | derivable | M `fl:5055-5116` |
| Share group | `launch.py` default with the base layer: tokens `sharingd`, `sharesheet` (genuine sharingd as a demand job, in-process sheet and extension registry, STOPGAP), plus the LaunchServices half | per launch | derivable | M `launch:237-251` |
| Learned services | `down` (the core's stop tail: hostfacts `learnServices`): an app that died without services gets `pending`, then `on` or `off` | `AGENT/services-learned-2.json` (rows of the older `services-learned.json` are not read: its stop took live apps for gone), keyed by **bundle id** | derivable, host-learned | M `fl:2410-2459` |
| Data container | runner, per `up`: HOME = CFFIXED_USER_HOME = `/Users/runner`, TMPDIR = `/Users/runner/tmp/`. Seeded dirs: `Library/{Preferences,Caches,Application Support}`, `Library/Caches/<bid>`, `Library/Application Support/<bid>/RCTAsyncLocalStorage_V1`, `Documents`, `tmp`, `Library/Keychains`. Preference seeds: `com.apple.assistant.support`, `com.apple.keyboard.preferences`. | `<prefix>/Users/runner`. The prefix is a fresh, empty, owned `STATE/dn-<8hex>/p` (private tmpfs). **Not kept across `up`s**. Kept across relaunches in one session; `relaunch --reset` restores it. | derivable (empty) | M `run.py:1516-1525,1555-1606,2113-2129,3320-3549`, `fl:4274` |
| Device identifiers (identifierForVendor seed) | runner, created once per device | `PROT/device-identifiers[/devices/<dev>]` | derivable | M `launch:686-699` |
| User trust roots | `frostline device trust` | `STATE/trust/roots`, seeded into each launch home | optional, user state | M `fl:5258-5279`, `run.py:1573-1578` |
| `.lproj` / localisation | **no handling for the app**: `.lproj` dirs are copied verbatim, no pruning. Every installed launch passes `-AppleLanguages (en) -AppleLocale en_US`. The `.lproj` rule in `resource_view.py` applies only to runtime framework bundles in the view. | - | - | M `launch:849`, `run.py:2504`, `ui-runtime-inputs/resource_view.py:811-831` |

## 3. What is computed at `add`, at first launch or in a background pass

| field | who computes it | where stored | required or derivable | code |
|---|---|---|---|---|
| Warm-up launch + first screenshot | `add` (skipped with `--no-warm` or while a session is live). Traced unless other devices are live. Services stay off when the app needs them and no registration is kept yet (`noautoservices`). | `STATE/shots/<name>-first.png`, run under `STATE/runs/<sid>` | derivable | M `fl:5175-5208` |
| Per-file content hashes | `stage_app` on every `up`, through the verdict store: a full sha256 is reused only while (dev, inode, size, mtime_ns, ctime_ns) is unchanged | `PROT/verdicts` | derivable (`FROSTLINE_VERDICTS=off` = full hashing) | M `canon/stack/tools/verdict_store.py:1-55`, `fl:799-802` |
| First-touch order record | `add` (after the warm-up), `prewarm`, the background pass (after a shared-cache build: `_bg_reorder`; stale or missing queue: `_bg_restale`). One evicted launch is traced to first UI plus 2 s. It is recorded again when more than 25% is uncovered. | `PROT/readahead/o<31hex>.order.marshal`. key = sha256([**resolved app path**, `'none'`, variant]). Content `{version 2, recorded, stats, order: [(t_ms, path, dev, inode, size, mtime_ns, ranges)], dirs}`. | **derivable, advisory**. Replay only prefetches. Entries whose file identity differs are skipped. | M `fl:1102-1114`, `fl:4813-4898`, `ra:1-56`, `ra:trace` |
| v1 working set | the supervisor, only on the **no-first-UI** path | `PROT/readahead/<sha256(app source path)[:32]>.marshal` `{version 1, files: [(path, dev, ino, size, mtime_ns, ranges)]}` | derivable, advisory. The replay falls back to it without an order record. | M `fl:2236-2241`, `ra:147-212` |
| Warm skip | `readahead replay-order` at each `up`: 96 sampled ranges probed with `RWF_NOWAIT`. At least 90% resident: no replay. A decision, **not a stored marker**. | `PROT/readahead/.replay-last.json` (summary) | derivable | M `ra:222-228`, `ra:813-875` |
| Last admitted generation per variant | `_order_check` (detached after first UI) | `PROT/readahead/.gen-last.json` | derivable | M `fl:1160-1183` |
| Stale/missing queue | `_order_check`: `ra.freshness` = `generation` (names another shared-cache generation and none of this one), `files` (under 75% of bytes have a matching identity) or `missing` (added app with no default record) | `PROT/readahead/.stale.json` (+ `.stale.lock`), result in `STATE/runs/<sid>/order-check.json` | derivable | M `fl:1222-1285`, `ra:651-689` |
| Variant record decision | `_order_variant`: at the first launch of a variant that has no record, its live pages are compared with the default record. `same` (at most 3% miss, at most 75% unmapped) replays the default record; `own` queues a new recording. | `PROT/readahead/.variants.json` | derivable | M `fl:1288-1331` |
| Provider helpers (DisplayHost, observer dylib, lsregister, ...) | each launch replays the kit's prebuilt store: key = sha256(step name, normalised argv, sha256 of every run/SRC input). A missing entry fails the launch. **No step's argv names the app.** | `KIT/prebuilt` (read-only, replayed as symlinks) | kit content, not per app | M `run.py:1219-1328`, `launch:857` |
| Host-native helpers (mDNSResponder template, LZFSE decoder) | built once at kit build | `KIT/prebuilt-dnssd/<kit_key>/`, `KIT/prebuilt-native/` | kit content, not per app | M `canon/stack/tools/kit_native_prebuilt.py:1-20` |
| Resource view, base-layer custody | first launch on a state (`setup` runs Settings once for this) | `STATE/views/<key>/`, `PROT/layercache` | derivable, app-independent | M `ui-runtime-inputs/view_cache.py:1-25`, `launch:419` |
| Simulator shared cache | background job `_cache-build` on device `bgcache` (`setup` with `--cache later`, or `_cache_lazy` after an `up` that found no generation, at most 2 tries per key), or `prewarm --cache now`. key = sha256(runtime receipts, view key, host-support digests, tools receipt, generator). Admitted only when every image identity matches. | `PROT/dyld/<64hex>/`, newest 3 kept. `AGENT/bgcache.json` (tries per key, reorder state). | derivable, **app-independent** | M `ui-runtime-inputs/dyld_cache.py:1-70`, `fl:4430-4551` |
| Setup prewarm marker | `setup` after Settings reaches its first screen | `STATE/prewarm-core.json` `{core_sha256}` | derivable | M `canon/stack/tools/frostline_setup.py:1628-1693` |
| Deferred setup order **[main]** | `prewarm --order later` (setup): the order record of setup's apps is taken by the background job after the shared-cache build | `AGENT/setup-order.json` | derivable | M main `fl:_setup_order_defer`, `_bg_reorder_apps` |

## 4. The edit loop: a changed executable on a running device

The case: one app is installed and running, the build changes only the main executable (or one embedded framework), and the build stream wants the new code on screen without starting a new session. The baseline today is 9.0 s from save to a changed screen, of which `up` is 6.8 s (the build stream's measurement, not from code).

### 4a. What a changed executable invalidates

| item | key or check | after an executable-only (or one-framework) edit | code |
|---|---|---|---|
| Staged copy `STATE/frostline-apps/<bid>-<d12>/` | d12 = sha256 of the receipt, which lists every entry's sha256 and the source path | **a new directory and a full copy of the bundle on every edit**. Old directories are never deleted, so disk use grows by one bundle per edit. M (no deleting code). | M `fl:stage_app` (`fl:775-838`) |
| `STATE/apps/<Name>.app` (only when going through `add`) | the stored tree sig (`app_records.source`: relpath, size, mtime_ns, mode, link) | changed, so `add` copies the build again. The old copy is removed (rename, then rmtree), so it does not grow. | M `flh:add_app`, `flh:added_unchanged` |
| Content verdicts | (dev, inode, size, mtime_ns, ctime_ns) per file | only the changed files are hashed again | M `verdict_store.py:1-7` |
| First-touch order record | key = sha256(resolved app path, `'none'`, variant). **No executable identity or hash.** | The same record is still **replayed**, not rejected. Its app entries name files in the previous staged directory. That directory still exists with the same identities, so the replay reads the **old** copy's pages, and the new copy gets no prefetch (its pages are freshly written, so it is mostly resident anyway: I). `freshness()` reports `files` only when under 75% of the record's bytes still match. The app is usually a small share next to the runtime and shared cache (I), so the record stays "current" and is not recorded again. | M `fl:readahead_order_key` (`fl:1106-1114`), `ra:replay_order`, `ra:freshness` |
| Kept LaunchServices registration | key = (store key, **resolved staged path**, sha256(Info.plist), executable size/mtime_ns/**inode**) | **missed on every edit** (new staged path and new inode). The registration helper runs again, and the app waits for `lsregister.ready` (up to 30 s). The `run.py` comment measured 4.0-6.8 s per registration. A new `PROT/lsd-store/app-<key>/` copy of the store is written each time and never pruned. | M `run.py:530-543`, `run.py:2235-2248`, `run.py:2585-2587` |
| LaunchServices system store | runtime-only key | unaffected | M `run.py:2190-2201` |
| Simulator shared cache | runtime receipts, view key, host libraries, tools, generator | unaffected. App images are not in it; dyld_sim loads the executable and embedded frameworks from disk at each process start. | M `ui-runtime-inputs/dyld_cache.py:1-18` |
| Per-app link cache | none exists. Compile and prebuilt steps take no app input. | nothing to invalidate | M `run.py:1219-1328` (no `command()` argv names the app) |
| Resource view, base-layer custody, prebuilt store | app-independent | unaffected | M section 3 |
| Signature status / cdhash / identity | csops opens the executable by its host path on **every call** (D69) | takes effect at the next process start. No code compares CodeDirectory page hashes with the file (no page-hash code in any Darling patch), so a stale ad-hoc signature from a Linux linker is not detected. A linker signature reports `CS_SIGNED` plus the CodeDirectory flags (`0x33f02` covers ADHOC 0x2 and LINKER_SIGNED 0x20000). | M D69, D73 (grep: no `nCodeSlots`/`hashOffset`) |
| Entitlements | `__TEXT,__entitlements`, slots 5/7, default set: read per call | the new set applies to the next process. App groups are created again by the observer's constructor in each new app process. | M D69/D80/D116, `app_groups.m:125-130` |
| Services and WebKit-bridge decisions | made by `launch.py` from the bundle **once per `up`** | **not re-decided on a relaunch**. A new WebKit link or a new File Provider appex needs `down` + `up`. | M `launch:181-196`, `launch:520-528` |
| App data container | per session | kept across relaunches (as on a device) | M `run.py:3510-3550` |
| Old executable's processes | the runner kills the app by exact PID, matching the executable **name** in its argv | a renamed `CFBundleExecutable` does not match. The generation is then killed as a whole 20 s after the request (`session_killed`). | M `run.py:relaunch_kill_app` (`run.py:425-445`), `run.py:3399-3417` |

### 4b. What `frostline relaunch` does today

| question | answer | code |
|---|---|---|
| Mechanism | The CLI writes `RUN/frostline-relaunch-<n>.req` (`{t, from_pid, generation, clear_state, reset, state_from, app}`). The runner takes it, kills the app, archives `frames/` as `frames.g<N>`, applies the reset rules to `Users/runner` and starts the next generation. The CLI waits for a new `client-pid.txt`, then ready (`ReadyWatch`, grace 30 s; `--timeout` default 120 s). | M `fl:_relaunch` (`fl:3480-3600`), `run.py:relaunch_take`, `run.py:3510-3550` |
| Does it restage the bundle? | **No.** There is no `stage_app`, no new receipt and no `verify_app` for the new generation. `verify_app` runs only before generation 1 and after the last one. | M `run.py:1472`, `run.py:3600-3601` |
| Default route (no `services`): what is reused | prefix, data home, DNS-SD daemon, Metro front, caches. **darlingserver is restarted** each generation unless the variant has `keepserver` or `device`. The same DisplayHost argv runs again, so **the same staged executable** runs again. A new build is not picked up. | M `launch:401-409` (c85d4a3), `run.py:3334-3350` |
| `relaunch --app PATH` | The CLI refuses only when the variant **string** contains `nodevice`, `noservices` or `norelaunch`, and requires `PATH/Info.plist`. The runner honours `body['app']` **only when a device host runs**, and a device host runs only with the hosted services (the `device` token is added inside `services_on`). On a default-route session the request is accepted and the **original app is relaunched silently**. | M `fl:3490-3495`, `launch:232-236`, `run.py:3517-3520` |
| `relaunch --app PATH` on a services session | darlingserver and the device host (lsd, container managers, securityd, ...) are kept. The new generation runs `PATH/<CFBundleExecutable>` **directly from PATH**: no copy, no receipt, no `verify_app`. It is registered with LaunchServices only if its resolved path was not registered earlier **in this session**. A same-path rebuild with a changed Info.plist (URL types, PlugIns) is **not registered again**, so the LaunchServices record is stale. | M `run.py:device_requests` (`run.py:605-631`), `run.py:3517-3520` |
| Can the guest read an arbitrary PATH? | not established from the code read (Landlock rules for app reads were not traced). I: PATH must at least be readable by the service user (`sudo -u frostline`). | I |
| Cost | No native-app measurement in the code. Docs, measured on the lab's React Native app: with `keepserver`, "the DisplayHost chain restarts in ~0.8 s; the app is up at +2.1-2.3 s"; the rest is the app's own startup. Refused when under 90 s of the session bound remain. | M `docs/AGENT-INTERFACE.md:385`, `fl:RELAUNCH_MIN_REMAINING_S` |
| Editing the staged copy in place | Do not. The service user owns it (I), verdicts are identity-keyed, and `verify_app` asserts every byte. A tampered staged dir fails the run's final check. It also fails every later `up` of the same source bytes, because `stage_app` reuses a dir whose `receipt.json` matches **without re-checking its files**. | M `fl:822-823`, `run.py:136-153` |

### 4c. The cheapest correct path today, and what a proper command needs

Cheapest correct path today (default route, every check intact):

```
frostline down
frostline up --app /path/to/build/Products/MyApp.app      # stable output path: stable order key
```

- Skip `add` in the loop. `add` copies the bundle into `STATE/apps` and `stage_app` copies it again. `add` without `--no-warm` also runs two extra launches. If `add` is used, use `frostline app add MyApp.app --name MyApp --no-warm` with a stable name. M `fl:cmd_add`
- Each edit pays: one full bundle copy plus hashing of the changed files (stage), a LaunchServices registration (new staged path), and the normal cold `up`. Disk grows by one bundle plus one LaunchServices store copy per edit until someone deletes `STATE/frostline-apps/<bid>-*` and `PROT/lsd-store/app-*` that no live session uses. M section 4a
- `relaunch --app` on a services session (`up --variant services`) is faster, but it skips the receipt and `verify_app` and can leave a stale LaunchServices record. Treat it as an experiment, not the contract. M section 4b

PROPOSED: `frostline relaunch --app PATH` that works on every route (or a `replace-exec` alias). Needed pieces:

| step | what | why | status |
|---|---|---|---|
| 1 | The CLI runs `stage_app(PATH)` and passes `{dir, receipt_sha256}` in the request body | the same receipt contract as `up` | PROPOSED |
| 2 | The runner checks the receipt sha256 and runs `verify_app` on the new staged copy before starting the generation; refuse on mismatch | integrity parity with `up` | PROPOSED |
| 3 | Without a device host, rewrite the DisplayHost argv app path and the bundle-id env keys (`LINUX_DISPLAY_APP_BUNDLE_ID`, `LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME`, `LINUX_UI_OBSERVER_BUNDLE`), as `device_requests` already does for the device host. Or refuse `--app` when no device host runs, instead of the current silent fallback. | fixes the silent relaunch of the old app | PROPOSED |
| 4 | Register with LaunchServices again when the **kept-store key** (`lsd_app_store_key`: path, Info.plist sha256, executable identity) changes, not when the path changes. For an executable-only edit, keep the staged path stable (step 5), so only an Info.plist change triggers registration. | the registration record comes from Info.plist and PlugIns (I: the executable bytes are not part of it) | PROPOSED |
| 5 | A stable live slot per source (for example `frostline-apps/<bid>-live/`, swapped atomically to the new content-addressed copy), or keep content addressing and pass the new path through. | stable path: no re-registration, stable order-record identities | PROPOSED (trade-off: a live slot is no longer content-addressed; step 2 keeps it verified) |
| 6 | Delete the previous staged dir once no generation uses it; prune `frostline-apps/<bid>-*` and `lsd-store/app-*` not used by a live session, keeping the newest 2 | stops the disk growth; makes the old app entries in the order record skip (identity gone) | PROPOSED |
| 7 | Order record: keep the key. Entries for deleted or changed app files are skipped by the per-file identity check. Do not add the executable hash to the key: that would drop the whole record (runtime and cache entries too) on every edit. | the cheapest correct choice | PROPOSED |
| 8 | Compare the bundle's services need (`app_services_need`) and WebKit links (`app_links_webkit`) with the session's decision; if they differ, refuse with "needs down + up" | launch.py decides these once per `up` | PROPOSED |
| 9 | Kill the old app by PID even when the executable name changes (use `client-pid.txt` and the stage-pid parent check only) | avoids the 20 s fallback kill | PROPOSED |

### 4d. As built: `up --dev` and `relaunch --app` (lab 4 L4-0140, turn 41)

The edit loop the build stream asked for (rung 2, `a private note`). M = MEASURED on lab 4
(8 CPUs, canon4.21.1 `37ef28d4` + L4-0140), I = INFERRED.

```
frostline up --dev --app BUILD/MyApp.app          # once: the device host (one darlingserver, the device jobs) for any app
# edit, build, then either
frostline relaunch --app BUILD/MyApp.app --until first-ui --json
# or the build stream's current shape
frostline app add BUILD/MyApp.app --name MyApp --no-warm && frostline relaunch --app STATE/apps/MyApp.app --until first-ui --json
frostline status --json                           # "app": {display, source, dir, bundle_id, receipt_sha256, executable}, "dev": true
```

| §4c step | as built | where |
|---|---|---|
| 1 restage | `stage_live`: the receipt as `stage_app` (every entry, sha256 through the verdict store), staged into the device's **live slot** `APPS/<bid>-live-<device>`. An entry whose path, sha256 and mode equal the slot's current one is **hard-linked** from it; the rest is copied. The new tree is built beside the slot and swapped in by two renames; the old tree is unlinked (a process still running from it keeps its files). M: 0.018-0.036 s per edit (hello, SpaceQuest 20 MB), against `add --no-warm` 0.12-0.14 s here. | `frostline.py stage_live` |
| 2 verify | the runner checks the receipt sha256, the receipt kind and path, and `verify_app` (every byte) before the generation starts; a mismatch ends the launch with the reason. The end-of-run check verifies each path against the receipt it last ran with (a live slot changes content). | `run.py relaunch_app_verify` |
| 3 route | **no argv rewrite on the default route** (the build stream's ask 1: there darlingserver and every device job restart each generation, app spawn 3.2 s vs 1.6-2.1 s). `relaunch --app` **refuses** a session without the device host, with the fix in the message; `up --dev` adds variant `device` (the device host and one darlingserver for any app; M: works without `services`). | `frostline.py _relaunch_stage`, `cmd_up` |
| 3b same app | `relaunch --app` takes a new build of the session's own app: the device keeps that app's saved data, home and caches. A build with another bundle id is refused with `app-differs` (`needs`: down + up, `next`: `frostline down; frostline up PATH`) before anything is staged or shown to the device. | `frostline.py _relaunch_same_app` |
| 4 registration | re-registered when the **(path, Info.plist + every PlugIns/*.appex/Info.plist)** key changes, computed when the generation starts; lsd keeps one record per path, so only a path's last registration counts. M: an executable-only edit skips it; an Info.plist change (renamed executable) registers once (+0.6 s app spawn); switching back registers again. | `run.py device_reg_key` |
| 5 stable slot | the live slot (per bundle id and device). `up --dev` stages into it too, so even the first `relaunch --app` keeps the path. | as step 1 |
| 6 prune | at every `up` and `relaunch --app`: content-addressed `APPS/<bid>-<d12>` keep the newest 2 per bundle id plus every live session's; `lsd-store/app-*` keep the newest 2 per app path and none for a path that is gone. M: 5 `up`s of new builds per app left 2 dirs per bundle id (+ the slot). | `frostline.py prune_staged` |
| 7 order record | key unchanged (app source path); the slot's path is stable, so its app entries stay valid; changed files are skipped by identity. | unchanged |
| 8 decisions | refused with "run frostline down, then up" when the new build needs what the session did not start with (a File Provider extension: services; a WebKit, SafariServices or AuthenticationServices link). A need that went away is allowed. | `frostline.py _relaunch_stage` |
| 9 kill | the runner kills the exact PID from `client-pid.txt` when its parent is this generation's stage-two image, whatever the executable is called. M: renamed `CFBundleExecutable`, old app gone at 0.08 s (no 20 s fallback). | `run.py relaunch_kill_app` |
| ask 2 | `--until first-ui` returns at the first UI frame (a first-UI-only poll every 50 ms; `poll()` could spend 1 s on ui-ready's next frame). `frostline wait --still` for the rest. | `ReadyWatch.poll_first` |
| ask 3 | **`--app-only`: built in L4-0141, see §4e.** | §4e |

**Timings (M, medians of 5, save = the build's file rename, first UI from the relaunch's own clock):**

| app, edit | `relaunch --app BUILD --until first-ui` | `add --no-warm` + `relaunch --app STATE/apps/X.app --until first-ui` | `relaunch --app BUILD` (returns at ready) | `down` + `up --app BUILD` (returns) |
|---|---|---|---|---|
| SPMHello (SwiftUI, built on Linux), executable string | **2.62 s** (save → return 2.64) | **2.86 s** (2.88) | first UI 2.71, returns 3.99 | 7.92 s |
| SpaceQuest (Xcode Debug), `Spacequest.debug.dylib` | **3.30 s** (3.32) | **3.56 s** (3.58) | | 7.43 s |
| SpaceQuest, resource (`license.txt`) | **2.67 s** (2.70) | **2.93 s** (2.95) | | |

- The changed screen was checked for hello: the new string was in the ui-tree after every relaunch and every `up` (20 of 20).
- Inside a relaunch (SpaceQuest exe): request taken 0.08-0.14 s, frames archived 0.23-0.34, DisplayHost 0.73-0.85, app spawn 1.63-1.90, first UI 2.5-3.8. The executable edit costs about 0.7 s more than the resource edit at the app's own start (I: the new 9 MB debug dylib is mapped and bound fresh).
- Build time is not included (the build stream's 0.58 s hello / 1.63 s SpaceQuest); lab 4 made the "build" by rewriting one file the way a linker does (temp file + rename).

### 4e. As built: `relaunch --app-only` (lab 4 L4-0141, turn 42)

```
frostline up --dev --app BUILD/MyApp.app                                  # once (the device host)
frostline relaunch --app BUILD/MyApp.app --app-only --until first-ui --json   # every edit
frostline relaunch --app-only --until first-ui                            # the same build again (a clean app start)
```

The generation stays: darlingserver, the device host and its jobs, DisplayHost, the FrontBoard host, the genuine CA server and
the generation's own jobs. Only the app process is replaced: a new scene client for the same bundle id. The app data container
is kept, as when an app is relaunched on a device.

| piece | as built | where |
|---|---|---|
| request | The CLI restages into the live slot (§4d step 1) and writes `RUN/frostline-relaunch-<gen>-ao<n>.req` with `app_only`. The runner verifies the receipt and every byte (`relaunch_app_verify`), writes `frames/app-only.req`, then kills the app by its exact PID. The generation does not end. | `frostline.py _relaunch_app_only`, `run.py app_only_start` |
| child loop | A device generation's DisplayHost waits on its app child in a loop. When the child exits and `frames/app-only.req` can be renamed to `.taken`, it replaces the child (the same argv and environment) instead of ending the generation. An exit without a request ends the generation as before, so a crash still reaches the runner. `frames/app-only.ready` marks a capable DisplayHost; `frames/app-only.done` names each replacement. | `launcher.c app_child_wait_loop` |
| scene teardown and recreate | The old child's audit, leases and admissions are retired. Every owner drops the old child's connection and reservation and accepts the next child after the same audit and lease checks: the FrontBoard bridge (old host scene invalidated), the UIS listener, HID delivery and observer, the keyboard service (registry rebinds), and the IOHID transport (a new service port; the touch injector keeps its transport). The resource generation moves on, so the new scene has a new identifier and no old lease can match. | `display.c linux_display_child_replaced`, the owners' `reopen` |
| layer tree | The genuine CA output drops the old scene's roots, lanes, damage baseline and its generation and child binding; the server, display, owned context and buffer stay. The screen keeps the old frame until the new scene's first frame is composed (only the changed area is copied). Clearing it left the screen blank: MEASURED "Damage empty; framebuffer untouched". | `genuine_ca_output.m resetForNextChild` |
| evidence and channels | The old child's `uis-initialization-*` rows, audit file, observer text channel and `frostline-ui-ready` move to `frames/app-only.<n>/`. The evidence bound counts the new child's rows (indexes stay unique: an early version reset the index and died on EEXIST under a late write, MEASURED). The CLI resets its text and context counters; the input-plan channel (DisplayHost's injector) continues. | `display.c app_only_archive` |
| refusals | With the reason, `needs`, and the next command (a full relaunch): no device host; a DisplayHost without app-only; another bundle id; any change in the Info.plist set (the app's or an appex's: scene setup and registration); changed entitlements (`__TEXT,__entitlements`, signature slots 5 and 7); `--clear-state`, `--reset`, `--state-from`; DisplayHost past 3/4 of its fd limit. New services, WebKit or view-service needs are refused as for every `relaunch --app`. A runner refusal (the build is not in the slot this generation runs) becomes a full relaunch, and the CLI says so. | `_app_only_refusal`, `app_only_start` |
| first UI | The new scene's first committed level-0 frame (a new context row) with a nonblank screen. | `ReadyWatch.poll_first` |
| restage | `stage_live` keeps its own identity-keyed hash cache beside the slot (path → dev, inode, size, mtime_ns, ctime_ns, sha256). Loading the whole content-verdict store cost 0.35 s per relaunch (MEASURED: 32 marshal files, 6.8 MB); now 0.003-0.016 s. The runner still checks every byte. | `frostline.py _LiveIds` |

**Timings (M, lab 4, 8 CPUs, canon4.21.1 + L4-0140 + L4-0141, medians of 5; save = the build file's rename; first UI and return
from the relaunch's own clock):**

| app, edit | `--app-only` first UI | `--app-only` save → return | full `relaunch --app` first UI (same build, same turn) |
|---|---|---|---|
| SPMHello (SwiftUI, built on Linux), visible string | **0.71 s** (new label in the ui-tree 5/5) | 0.86 s | 2.54 s |
| SPMHello, executable relink (LC_UUID) | **0.60 s** | 0.75 s | |
| SpaceQuest (Xcode Debug), main executable relink | **1.06 s** | 1.20 s | |
| SpaceQuest, `Spacequest.debug.dylib` relink | **1.09 s** | 1.23 s | 2.76 s |

**Re-measured on canon4.22.1 (M, `~/c4221` = the sealed kit `434d5932` + L4-0141, after its shared cache was admitted; medians of 5):**

| app, edit | `--app-only` first UI / return | full `relaunch --app` first UI |
|---|---|---|
| SPMHello, visible string | **0.67 s** / 0.83 s | 2.70 s |
| SPMHello, executable relink | **0.60 s** / 0.76 s | |
| SpaceQuest, main executable relink | **1.99 s** / 2.16 s (1.63-2.12) | |
| SpaceQuest, `Spacequest.debug.dylib` | **1.43 s** / 1.60 s | 2.72 s |
| 50 cycles, hello | 50/50, median 0.60 s, p90 0.83, max 1.01; ui-tree and tap-label after | |

- SpaceQuest's main-executable edit misses 1.5 s on canon4.22.1. The time is the app's own start after the spawn (about 1.8 s; a 0.46 s wait before its audio HAL open in the sampled cycle, against 0.19 s in a dylib cycle). It is not the replacement (spawn at 0.08-0.18 s) (I: app-side variance).
- Measured before the shared cache was admitted (a fresh install's background build, 603 s), every launch ran uncached: hello app-only 1.24-1.37 s, full 2.87 s. Measure the edit loop only after `setup`'s cache build has finished.

Inside an app-only relaunch (hello): restage 0.002-0.016 s, request taken 0.04-0.10 s, app exit +0.01-0.03 s, replacement
spawned 0.01-0.06 s after the exit (DisplayHost's replace step 10-56 ms), first UI 0.45-0.6 s after the spawn.

**50 consecutive cycles (M, hello, a new string each time):** 50/50, first UI median 0.62 s, p90 0.68 s, max 0.71 s. After them,
`ui-tree` showed the 50th string and `tap-label` on it ran (injector `done`). Sampled every 10 cycles:
- sockets of the session's processes: 120 → 118 (flat);
- device tree after 50 cycles: 13 processes, one app process;
- DisplayHost RSS 297 → 311 MB (+14 MB, flattening after cycle 20), threads 50 → 68-72 (flat after cycle 10);
- DisplayHost fds 182 → 357 (about +3.5 pipes per cycle; limit 4096, so the CLI hands over to a full relaunch at 3/4, about
  800 cycles);
- darlingserver RSS 51 → 114 MB (about +1.2 MB per replaced app, linear; its fds are flat at about 200). A full relaunch on the
  device host keeps darlingserver too, so this is not specific to app-only (I); canon4.6 measured ~45 MB per killed app on a kept
  darlingserver before. Not bounded here: an edit loop of 500 app-only edits would add about 0.6 GB.

## 5. Safe optional hints

Two facts constrain every hint:

1. **Nothing goes inside the `.app`.** `stage_app` hashes every file in the bundle into the receipt, so a hint file inside the bundle changes the receipt digest, the staged directory, the LaunchServices app-store key and the app's own view of its bundle. The bundle would then differ from the Xcode build. Hints belong **beside** the bundle, as `add` already keeps `<Name>.source.json` and `<Name>.launch.json` next to `<Name>.app`. M `fl:793-822`, `flh:315-326`. PROPOSED: one sidecar directory `<Name>.app.frostline/`, which `add` reads and never copies into `STATE/apps/<Name>.app`.
2. **Every derived item is bound to this host's file identities** (absolute host paths, dev/inode/mtime) or to runtime receipts. A copy made on another machine cannot match any of today's keys, so it is ignored or refused rather than misused. The table says, for each candidate, which check rejects it and what would make it useful.

| hint | today's check against a stale or foreign hint | effect if the hint is deleted | proposal |
|---|---|---|---|
| Launch-order record | Key = sha256(resolved app path on this host, `'none'`, variant). A foreign file is never even looked up under its own name. If it were copied to the key path, each entry's (dev, inode, size, mtime_ns) is checked at replay (`ra:replay_order`, `_warm_sample`) and every mismatch is skipped. `freshness()` would call it stale (`files`) and queue a new recording. M | `_order_check` queues `missing` for an added app; the background pass records it. One cold launch without prefetch. M `fl:1250-1258` | PROPOSED `order-hint/1`: entries as (bundle-relative path, sha256, size, ranges, t_ms), **bundle files only**. Runtime and shared-cache entries are host-specific and must be dropped. At `add`, compare each sha256 with the receipt entry for that path. Translate only the matches to the staged copy's (path, dev, inode, size, mtime) and write a normal record under the order key. Any mismatch drops that entry. A missing or broken hint means no record (today's path). Recommendation: low value. The background pass already records it on the host. |
| Prebuilt / link cache | The kit prebuilt store has no app input. Each entry key covers argv plus the sha256 of every input, and replay checks each output's sha256. M `run.py:1270-1317`. The shared cache is admitted only if every image's identity matches (`dyld_cache.py` docstring). | none (no app-level link cache exists) | Nothing to pre-bake per app. Do not ship a shared cache. It would be refused, and it is runtime-only anyway. |
| Entitlements plist | **No sidecar is read.** Entitlements come only from the executable (section, then slot 5/7, then the default set). M D69/D80/D116 | not applicable | Embed them as Xcode does: `ld -sectcreate __TEXT __entitlements <plist>` (I: matches Xcode's simulator link per the D69/D80 comments). Optionally also ad-hoc sign with the same plist. If a sidecar is ever added (PROPOSED, discouraged): use it only when the executable carries none, and bind it by the sha256 of the executable. A mismatch means it is ignored. |
| Localisation list | **Nothing reads one**; no `.lproj` pruning exists. M | none | None needed. A list would be ignored. |
| LaunchServices kept registration | Key includes the staged app path and the executable's **inode** on this host, so a foreign store can never match. M `run.py:538-543`. **Gap:** a hit copies the `*.csstore` files without checking them against the sha256s in `complete.json` (M `run.py:2238-2245`; same for the system store, `run.py:2203-2208`). | `add`/first launch registers again (4-7 s, or the ~3 min first seed). M | PROPOSED: verify `complete.json` hashes on load and treat a mismatch as a miss. Not pre-bakeable. |
| Content hash manifest | `stage_app` always hashes, through the identity-keyed verdict store. M | none | PROPOSED (low value): a sidecar `{relpath: sha256}` used only as a cross-check at `add` (warn on mismatch). Never skip the hashing. |
| Services need | Derived from the bundle (File Provider appex), learned per host, or set with `--variant services`. M | derived again | Not a hint. The bundle already says it. |
| Variant decision, `.gen-last`, stale queue | Measured on this host (page tables, admitted generation). M | derived again | Not pre-bakeable. |

Build-side practice that keeps today's checks happy (no hint files needed):

- **Re-add without new inodes.** `add` keeps a build as `unchanged` only when the tree's relpath, size, **mtime_ns**, mode and link targets all match (`flh:_tree_rows`). Copy builds with preserved mtimes (`cp -p`, `rsync -a`) and keep `--name` stable. The order key also contains the resolved app path, so a temporary `up --app /tmp/x.app` path gets a new key every time, and no `missing` record is queued for a path outside `STATE/apps`. M `fl:1264-1269`
- **Bundle shape:** a thin or fat arm64 Mach-O with `LC_BUILD_VERSION` platform iOS simulator. Entitlements in `__TEXT,__entitlements` when the app needs groups or keychain sharing. Symlinks that stay inside the bundle. `CFBundleSupportedPlatforms` containing `iPhoneSimulator` (or absent).
- **Deletion test** (proves the hints are optional): remove `PROT/readahead/o*.order.marshal`, `PROT/lsd-store/app-*`, the app's `source` record in the state store and `STATE/frostline-apps/<bid>-*`. The next `add`/`up` derives all of them again (sections 2 and 3).

## 6. Version differences that matter here

| topic | HEAD (`c85d4a3`, lab 4) | main (`2de33af`, canon4.21) |
|---|---|---|
| Order-record tracer scope | Follows only the launch's own processes. A concurrent `frostline app add` copy in a systemd scope is excluded (L4-0138). M `ra:_in_scope`, `_descends` | Follows every new process of the user. |
| Setup's first order record | taken in `prewarm` right after the launch | `--order later`: deferred to the background job after the shared-cache build (`AGENT/setup-order.json`) |
| Readiness of native apps | `ui-ready` milestone, or frame-stable after a 60 s grace | Also "settled" (10 s, then 2 s of quiet frame) or "settle-cap" (25 s), **only when no `main.jsbundle` is embedded and no Metro is used** |
| Everything in sections 1-2 | same | same |

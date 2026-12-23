# Frostline install contract: what `add` and `up` need from an app bundle

This document is for the build stream, which builds iOS-simulator `.app` bundles on Linux without Xcode. It covers what `frostline app add` and `frostline up` require of a bundle, what they register, and what they compute at `add`, at first launch or in a background pass. It closes with the build-side hints that could be added safely. It was written from the source code only. Nothing was run. The rule it serves: Frostline is judged on Xcode-built apps, so every build-side hint must stay optional. An app must run the same way with every hint deleted.

Code read:

- HEAD `c85d4a39d444c5c45ebbcbcc032966b7b0a1b455`: canon 4.20 with later fixes. Section 4 was added at `448edf2`, two commits later. Those commits change no install-relevant code: they add the AX lookup cache and a scoreboard build variant, and `frostline.py` and `readahead.py` are unchanged. `run.py` line numbers in this document are at `c85d4a3`; at `448edf2`, add 2 to lines after 955 and 21 to lines after 2540.
- main `2de33affd027049f65ff746b44abeb251a5db8e4`: canon 4.21.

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
- `run.py` = `runtime/app-runner/run.py`, the runner, generated as-is by `canon/stack/runner/gen_runner.py`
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
| `UIDeviceFamily` | `up`, `relaunch --app` and `test xctest`, only on an iPad (`--device-type ipad-a16`) | - | optional. An app that names iPhone (1) and nothing else is refused there: an iPad shows it in a window of an iPhone's size, which is not drawn. On an iPhone it is not read. | `fl:_app_for_device` |
| `CFBundleURLTypes`, `UIRequiredDeviceCapabilities`, `CFBundleLocalizations`, `UILaunchScreen`, scene manifest | **not read by Frostline code**. The genuine lsd reads the bundle at registration ("URL schemes, document types ... is what LaunchServices itself reads", `ls_register.m:5-7`), and UIKit reads it at run time. | - | not checked. The screen is the device type's own (`frostline device types`; 402x874 points on an iPhone 17), whatever the app says. | M (absence: grep over `canon/stack` and `runtime/`) |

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
| Every Mach-O except `Watch/` (MH_EXECUTE, MH_DYLIB, MH_BUNDLE) | platform 2 becomes 7, minos and sdk kept; `LC_VERSION_MIN_IPHONEOS` becomes an `LC_BUILD_VERSION` (8 bytes from the header padding, refused when there is none); a fat file becomes its arm64 image | dyld refuses an iOS-platform image: plist rewritten, Mach-O not, the app exits with "Library not loaded: /usr/lib/libSystem.B.dylib" (M, 12-11) | `devicemacho.go` |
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
| First-touch order record | `add` (after the warm-up), `prewarm`, the background pass (after a shared-cache build: `_bg_reorder`; stale or missing queue: `_bg_restale`), only when no device was used for 5 minutes (until then a note, `AGENT/bgcache.due`, that the core looks at once a minute). One evicted launch is traced to first UI plus 2 s. It is recorded again when more than 25% is uncovered. | `PROT/readahead/o<31hex>.order.marshal`. key = sha256([**resolved app path**, `'none'`, variant]). Content `{version 2, recorded, stats, order: [(t_ms, path, dev, inode, size, mtime_ns, ranges)], dirs}`. | **derivable, advisory**. Replay only prefetches. Entries whose file identity differs are skipped. | M `fl:1102-1114`, `fl:4813-4898`, `ra:1-56`, `ra:trace` |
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

## 4. The edit loop: a new build on a running device

```
frostline up --dev --app BUILD/MyApp.app                       # once: a device whose host stays up between builds
frostline relaunch --app BUILD/MyApp.app --until first-ui      # after every build
```

`relaunch --app` restages the new build and verifies it as `up` does, then starts the app again: the device's jobs and
LaunchServices stay up, and the app keeps its saved data, home and caches. It needs a session started with `up --dev`.

`relaunch`, with or without `--app`, replaces only the app's process when that gives the same result. It starts the device's
services again with it (the display host and the jobs behind it, about 0.8 s more) when it must, and nobody has to choose. The
reply says which in `replaced` (`app`, `services`, or `device` for a restart that turns WebGL on or off) and the reason in `why`.
The services start again when:

- the build differs in what they were set up from: Info.plist or a translation of it (`InfoPlist.strings`), the entitlements,
  or any file of an app extension;
- `--clear-state` was given;
- the app was not running, or the session has no device host;
- in this launch a permission was changed, the screen was turned or its regions were changed, or the frames are frozen or
  being stepped;
- the app is behind the home screen or the lock screen, or a system prompt is on the screen;
- the device has used three quarters of the 65,536 inputs it takes in one launch, or the display host three quarters of its files.

When only the app is replaced, the rest of the device stays as it was: the clipboard, the simulated location, the Bluetooth
radio, light or dark, and the notifications that were delivered or are waiting.

A build of another app (another bundle id) is refused with `app-differs` and the next command: `frostline down`, then
`frostline up` with that build. All of its options: [the command reference](../../docs/reference/cli.md#frostline-relaunch).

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

| topic | HEAD (`c85d4a3`) | main (`2de33af`, canon 4.21) |
|---|---|---|
| Order-record tracer scope | Follows only the launch's own processes. A concurrent `frostline app add` copy in a systemd scope is excluded. M `ra:_in_scope`, `_descends` | Follows every new process of the user. |
| Setup's first order record | taken in `prewarm` right after the launch | `--order later`: deferred to the background job after the shared-cache build (`AGENT/setup-order.json`) |
| Readiness of native apps | `ui-ready` milestone, or frame-stable after a 60 s grace | Also "settled" (10 s, then 2 s of quiet frame) or "settle-cap" (25 s), **only when no `main.jsbundle` is embedded and no Metro is used** |
| Everything in sections 1-2 | same | same |

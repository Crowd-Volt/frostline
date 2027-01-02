# Building the Frostline kit from source

This page is for building the kit yourself. To use Frostline, install a release instead ([docs/install.md](docs/install.md)).

The kit is the one archive a release ships: `frostline-kit-RELEASE.tar`. It holds Frostline's code and metadata only. It
holds no part of iOS, the simulator runtime or Xcode. Apple's files reach a machine only from the person who runs it,
out of their own copy of Apple's software. This page says which parts are ours, which come from other open source
projects (each pinned by version and sha256), and which you supply yourself.

> Frostline is an independent project. It is not affiliated with, endorsed by, or sponsored by Apple Inc. You get Apple
> software from Apple under Apple's terms. Read those terms and follow them; this page does not tell you what they allow.

## 1. What you need

| | |
|---|---|
| Build machine | ARM64 (`aarch64`) Linux, Ubuntu 24.04 arm64. The machine requirements in [docs/install.md](docs/install.md) section 1 apply, as the build installs and runs its own launches |
| Tools | `git`, `python3` (3.12), `tar`, `xz-utils`, `zstd`, `curl`, `cmake`, `ninja-build`, `bison`, `flex`, `m4`, `build-essential` (the pinned Swift toolchain links against its libstdc++), `golang-go` (any Go from 1.21 on: it fetches the pinned one itself), `pkgconf`, `libllvm19` and `libdrm2` (the Vulkan driver is built and run once), and the packages `install.sh --check` names. The core build's own tools are pinned in `runtime/arm-bootstrap/inputs.lock.json` and fetched by it |
| Disk | About 70 GB free: your runtime copy (17 GB), the core build (about 25 GB: its work folder 16 GB, then compose copies the sources twice and builds), our dylibs' toolchain (about 6 GB), the derived inputs (about 340 MB), the kit stage and the archive |
| Network | Outbound HTTPS to the open source hosts in section 3. Nothing in this build contacts Apple |
| From you | An iOS 26.5 (build 23F77) arm64 simulator runtime, and the iOS 27.3 simulator SDK of Xcode 27.3 (section 2) |

## 2. What you supply, and how to get it

**The iOS 26.5 (23F77) arm64 simulator runtime.** This is Apple's software, so it comes from your own copy. Two ways:

- On a Mac with Xcode, have Xcode download the iOS 26.5 simulator runtime, then copy it to the Linux machine.
  [docs/install.md, "Bring your own runtime"](docs/install.md#bring-your-own-runtime) gives the commands. What the build reads is the
  `RuntimeRoot` folder inside it: `iOS 26.5.simruntime/Contents/Resources/RuntimeRoot`.
- Or install a Frostline release on the build machine and run `frostline setup`, which sets up the runtime and checks it.
  `frostline setup --status --json` prints the setup `cache` folder; the build reads
  `CACHE/runtimes/ios-26.5-23F77-arm64/RuntimeRoot`.

The build checks the runtime's fingerprint before it uses anything in it: a canonical list of every path, kind, size,
execute bit, link text and sha256 in it must have the digest the tree pins
(`canon/stack/runtimes/ios-26.5-23F77.json`, `pins.base_layer.inventory_sha256`). Another build, or a copy that lost or
changed a file, is refused.

**The iOS 27.3 simulator SDK, from Xcode 27.3 (its build 24C60).** Our helper dylibs, the XCTest helper and the small
programs that a start of a device links are our code, but they are compiled and linked against Apple's simulator SDK.
The SDK comes with Xcode, which Apple offers to anyone with an Apple account. Its version has nothing to do with the iOS
that a device runs: the build reads the iOS 26.5 runtime alone, and everything built with the SDK asks for iOS 15.1 or later.
`canon/stack/kit/ours.lock.json` (`sdk.version`) names the version, and the build refuses another one, as the dylibs
would not be the pinned bytes. Copy
`Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs/iPhoneSimulator.sdk` to the build
machine: the folder itself, where the account that builds can read it. A link into another person's home folder does not
do. The commands below copy a link as a link, and the core's `record` then stops with `Permission denied`. A kit without
XCTest support (`"xct": "omit"` below) leaves the XCTest helper out; the other parts need the SDK all the same. The
XCTest files a test run loads come from each user's own Xcode when they install the kit
([TESTING.md](canon/docs/TESTING.md)). No kit carries them.

None of these files ever goes into the repository or a kit. The scripts refuse to write derived files into a checkout.

## 3. What the build fetches (pinned)

Every download is checked against its sha256 before use; a mismatch stops the build.

| Component | Version | Licence | From | sha256 | Used for |
|---|---|---|---|---|---|
| Darling (fork) | commit `b91f0948c47a` | GPL-3.0 and component licences | github.com/kkHAIKE/darling (`runtime/arm-bootstrap/inputs.lock.json`) | git commit + tree pins | the core, with our patch series (`canon/darling/series`) |
| Swift toolchain | 6.3.3 | Apache-2.0 | download.swift.org | `47126395429653fa…` | clang for the core, our helper dylibs and the Vulkan driver |
| Boost (Ubuntu) | 1.83.0-2.1ubuntu3.2 | BSL-1.0 | launchpad.net | per package in `runtime/arm-bootstrap/inputs.lock.json` | the core's build tools |
| Go toolchain | go1.25.14 | BSD-3-Clause | go.dev (the Go command's own toolchain download, checked by Go's checksum database) | Go's own | `frostline` and the core service |
| LZFSE | commit `e634ca58b482` | BSD-3-Clause | github.com/lzfse/lzfse | `ca98aa6644d44500…` | the runtime image decoder |
| mDNSResponder | 2881.120.11 | Apache-2.0 | github.com/apple-oss-distributions/mDNSResponder | `ddcb421d57df2696…` | the DNS-SD daemon devices use |
| TypeScript (native) | 7.0.2 | Apache-2.0 | registry.npmjs.org `@typescript/typescript-linux-arm64` | `c83d931ac9dd7549…` | Code Mode's type checks |
| React Native Skia headers | 2.4.18 | MIT (Skia: BSD-3-Clause) | registry.npmjs.org `@shopify/react-native-skia` | `a7d8ddfa2aba749a…` | headers React Native apps compile against |
| CanvasKit (built from Skia) | Skia `66108990f8f6` (canvaskit-wasm 0.42.0), emsdk 4.0.7 | BSD-3-Clause (its linked libraries: `stack/canvaskit/NOTICES.txt`) | skia.googlesource.com `skia` (`fetch_canvaskit.py --build`) | wasm `160f316c8d87…` | the live canvas draws device scenes in the browser |
| CanvasKit build toolchain (build only, never shipped) | gn `b2afae12…`, ninja 1.12.1.chromium.4, emscripten 4.0.7 (`ef4e9ced…`), node 20.18.0, Temurin JRE 21.0.13.1 (arm64) | BSD-3-Clause, Apache-2.0, MIT/NCSA, MIT, GPL-2.0 with Classpath exception | chrome-infra-packages.appspot.com, storage.googleapis.com/webassembly, github.com/adoptium | per machine in `canon/stack/kit/fetch_canvaskit.py` `TOOLCHAIN` and `JRE_SHA256`; emscripten's npm packages by its package-lock.json integrity | builds canvaskit.js and canvaskit.wasm; Skia's own fetch scripts never download them |
| Vulkan loader (Ubuntu `libvulkan1`) | 1.3.275.0-1build1 | Apache-2.0 | launchpad.net | `9459488a53ead304…` | the software Metal layer |
| Mesa lavapipe (Ubuntu's source package `mesa`, with our patches in `runtime/lavapipe/patches`) | 25.2.8-0ubuntu0.24.04.4 | MIT | launchpad.net | `097842f3e49d9968…` | the software Metal layer: its Vulkan driver, which `build_ours.py` builds |
| Indium | commit `15e3a7ba071f` | 0BSD | github.com/darlinghq/indium | git commit + tree | the software Metal layer, with our patches in `runtime/indium-metal/indium-patches` |
| cctools-port and apple-libtapi (build only) | commits `904de2a71d4d` and `fa9443738c1a` | APSL-2.0; Apache-2.0 with LLVM exception | github.com/tpoechtrager | git commit + tree | `ld`, which links our helper dylibs |
| ipsw | 3.1.742 | MIT | github.com/blacktop/ipsw releases | `18be07f5ffb3496a…` | the download kit's runtime setup only |
| 7-Zip | 23.01 | LGPL-2.1 (+ unRAR restriction; RAR code unused) | 7-zip.org | `34e938fc4ba8ca6a…` | the download kit's runtime setup only |

The full sha256 of each is in the file the component's fetch step reads: `canon/stack/setup/tools.json` (ipsw, 7-Zip),
`canon/stack/tools/frostline_stream.py` (LZFSE), `runtime/arm-dnssd/inputs.json` (mDNSResponder),
`canon/go/tools/typescript.py` (TypeScript), `canon/stack/kit/fetch_rnskia.py` (Skia headers), `canon/stack/kit/fetch_canvaskit.py` (CanvasKit),
`canon/stack/derive-spec/spec.json` (Vulkan loader), `canon/stack/kit/lavapipe.lock.json` (Mesa, and the packages and tools it is built with),
`canon/stack/kit/ours.lock.json` (Indium, cctools, Swift) and `runtime/arm-bootstrap/inputs.lock.json` (Darling, Swift, Boost). Their notices are in `THIRD-PARTY-NOTICES`, which every kit carries.

## 4. What is ours, in this tree

- The Frostline code: the `frostline` command and core service (`canon/go`, `canon/stack/tools`), the runner and launch
  code (`canon/stack`, `runtime/`), the installer and the kit builder (`canon/stack/kit`).
- The Darling patch series and its build scripts (`canon/darling`).
- The derive spec (`canon/stack/derive-spec`): for each input tree a launch needs, the path, mode, time and source of
  every entry, and Frostline's own files in those trees (our helper dylibs, the `libnetwork` re-export stub, the Vulkan
  driver and its manifest, and our iPhone 17 capabilities record, `canon/stack/capabilities`). The spec names Apple's runtime
  files by path and size. Their hashes are not in it: each one is a token that stands for a row of the runtime's
  canonical list, and the build fills it in from your own runtime.
- The XCTest helper's source (`canon/stack/xct`).

## 5. The commands, in order

Run them as an ordinary account (not root) in a clone of this repository, checked out at a release tag (`vX.Y.Z`): the
core's patch series must be that release's (see "Which series" below). Clone with git: a downloaded ZIP has no
commit, and the core build needs one. Folders outside the clone hold everything the build makes; no step
has a default folder, and each refuses without the one it needs. Replace `RUNTIME` with your `RuntimeRoot` folder and `SDK`
with your `iPhoneSimulator.sdk` folder.

```sh
B=~/frostline-build                      # outside the clone
mkdir -p "$B"/cache "$B"/work "$B"/ours

# 1. The pinned upstream archives: the Ubuntu package with the Vulkan loader, the React Native Skia headers; and the live canvas's CanvasKit, built from Skia at its pinned commit (about 6 min and
#    4.3 GB of build tree on x86_64 Linux, once per pin; the result is byte-for-byte the pinned files)
python3 canon/stack/kit/derive_inputs.py fetch --cache "$B"/cache
python3 canon/stack/kit/fetch_rnskia.py "$B"/cache
python3 canon/stack/kit/fetch_canvaskit.py "$B"/cache --build "$B"/skia

# 2. Our helper dylibs, built from this tree against your SDK, and the Vulkan driver; each must equal its pin
python3 canon/stack/kit/build_ours.py toolchain --work "$B"/ours
python3 canon/stack/kit/build_ours.py fetch     --work "$B"/ours
python3 canon/stack/kit/build_ours.py build     --work "$B"/ours --sdk SDK
#    The compiler folder that the next steps read: the same toolchain and your SDK, at the places they look for them. cctools
#    finds its libraries by the path it was built in, so that path is changed inside its files. It stays as long as it was:
#    `ours/toolchain` and `compiler/tools` have the same number of letters.
mkdir -p "$B"/compiler/.local/apple/sdk "$B"/compiler/tools/build-cctools/ld64/src/ld
cp -al "$B"/ours/toolchain/swift-6.3.3-RELEASE-ubuntu24.04-aarch64 "$B"/compiler/tools/
cp -a "$B"/ours/toolchain/cctools "$B"/compiler/tools/
grep -rlaF "$B"/ours/toolchain/ "$B"/compiler/tools/cctools | xargs sed -i "s|$B/ours/toolchain/|$B/compiler/tools/|g"
cp "$B"/compiler/tools/cctools/bin/arm64-apple-darwin-ld "$B"/compiler/tools/build-cctools/ld64/src/ld/ld
cp -a SDK "$B"/compiler/.local/apple/sdk/iPhoneSimulator.sdk

# 3. The inputs derived from your runtime (and SDK): checked by the runtime's fingerprint, then written to "$B"/derived
python3 canon/stack/kit/derive_inputs.py derive --runtime RUNTIME --out "$B"/derived --cache "$B"/cache \
  --ours "$B"/ours/out --sdk SDK --native-build "$B"/compiler    # or: --xct omit, for a kit without XCTest support

# 4. The core: Darling at the pinned fork commit, our base and patch series, linked against your runtime.
#    ARM_BOOTSTRAP_PRIVATE is the core build's work folder (sources, git mirrors, the Swift toolchain, Boost packages);
#    the fork clone goes in its fork/ folder (or pass --fork F to fetch, source and compose).
export ARM_BOOTSTRAP_PRIVATE="$B"/core-work
python3 canon/darling/base_replay.py fetch --all
python3 runtime/arm-bootstrap/core_build.py nested
python3 runtime/arm-bootstrap/core_build.py source --label pub
python3 runtime/arm-bootstrap/core_build.py toolchain
python3 runtime/arm-bootstrap/core_build.py deps
python3 canon/darling/core_public.py compose --source "$ARM_BOOTSTRAP_PRIVATE"/src/darling-pub --out "$B"/core
python3 canon/darling/core_public.py build  --out "$B"/core --link-root RUNTIME
python3 canon/darling/core_public.py record --out "$B"/core --link-root RUNTIME \
  --native-build "$B"/compiler   # the gates, then the core's records

# 5. The inputs file, then the kit
python3 canon/stack/kit/kit_inputs.py write "$B"/inputs.json runtime=RUNTIME sdk=SDK xct=build \
  derived="$B"/derived core="$B"/core cache="$B"/cache work="$B"/work
FROSTLINE_KIT_RELEASE=my-bootstrap bash canon/stack/kit/build.sh --inputs "$B"/inputs.json --out "$B"/out --bootstrap
```

**Which series the core is built from.** `compose` with no `--series-at` uses the series `canon/darling/series-at.json`
pins. The commit that claims a release's number writes that record, so a clone of a release tag builds that release's series.
It refuses, and names the file, when a pinned file differs from the record or from the commit you have checked out. To
build a series of your own (a patch added or changed), commit it and pass `--series-at HEAD`. The core's records then say
`"release_series": false`, and the kit is marked as not a release: `frostline version` and `frostline doctor` both say
`NOT A RELEASE`.

**Which seal the kit gets.** `build.sh` seals a tree build's core first. With `--release X.Y.Z` (the kit's number, as 4.42.0) the seal is a release seal,
which is refused unless the core's series is that release's. Without it the seal is a contributor seal, and the kit says
it is not a release. Only official releases pass `--release`.

**`--bootstrap`.** A kit built with no `record` input (the recorded prebuilt store: every clang/ld step a launch runs,
recorded once per launch variant on a host with the toolchain and SDK) is a `--bootstrap` kit. `FROSTLINE_KIT_RELEASE` is
its name: any that ends in `-bootstrap`. Launches on it compile
their own tool steps the first time. A release kit also carries the recorded store: `build.sh --record-prebuilt` (see the
head of `canon/stack/kit/build.sh`) writes it with a bootstrap kit installed, and its folder becomes the inputs' `record`.
`kit_inputs.py` names every other key the inputs file takes. The three test launches
among the variants need test bundles; `canon/stack/kit/xct-fixtures/build.py` builds small ones of our own on Linux.

`--native-build` names a folder (made in part 2 above) with the pinned Swift 6.3.3 toolchain under `tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64`
and cctools' `ld` under `tools/build-cctools/ld64/src/ld/ld`: the tools `canon/stack/kit/build_xct_helper.sh` uses. `derive`
refuses, and says why, when:

- the runtime is another build ("wants iOS 26.5 (23F77); … is iOS X (Y)"), or is not a `RuntimeRoot` folder;
- the runtime's fingerprint differs from the pin: a file is missing, extra or changed;
- a layout needs a runtime file that is not there;
- the SDK is another version, or the XCTest tools are missing;
- the output folder is inside the repository, or is not empty;
- a spec file differs from its pin, or the cache lacks a pinned package (run step 1).

**No build path in the core.** `core_public.py build` compiles every C, C++ and assembly file with `-ffile-prefix-map` and
`-fdebug-prefix-map` from the core folder, the toolchain, the host packages, the work folder (`ARM_BOOTSTRAP_PRIVATE`) and
your home folder to fixed names (`/frostline/core`, `/frostline/toolchain`, `/frostline/deps`, `/frostline/work`,
`/frostline/user`), so debug info, `__FILE__` and lambda names carry none of your paths. `record` reads each of the seven
artifacts and refuses, naming the artifact, one that still holds any `/home/` or one of those folders. The official release build
builds each release's core with these same commands, from a commit of this repository ([RELEASE.md](canon/ci/RELEASE.md)).

`core_public.py record` takes the same folder as `--native-build`: its guest probes compile with the clang, ld and SDK that
`runtime/arm-hello/hello.lock.json`'s `compiler` names under it (`tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64/usr/bin/clang`,
`tools/cctools/bin/arm64-apple-darwin-ld`, `.local/apple/sdk/iPhoneSimulator.sdk`). It refuses a folder without them before
any gate runs. Some of the probes run in a network of their own. For these `record` needs the `ip` command (Ubuntu's `iproute2`)
and an account that may make a user namespace, which Ubuntu 24.04 forbids until
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`; that setting lasts until the next restart.

## 6. Time

| Step | Time |
|---|---|
| 1. fetch | under a minute; CanvasKit's build takes about 6 minutes more, once |
| 2. our dylibs | about 6 minutes for the toolchain with 6 jobs, then under a minute each for fetch and the dylibs, and about a minute for the Vulkan driver |
| 3. derive | about as long as reading your runtime once (17 GB): about 20 minutes on a 16 GiB, 8-vCPU machine with a network disk; the trees themselves are about 340 MB |
| 4. core | about 21 minutes on a 16-vCPU machine: about 4 minutes each for the fork fetch and the sources, about 10 minutes for compose, under 2 minutes for the CMake build with 16 jobs; then the relink and record against your runtime |
| 5. kit | a few minutes, plus one recorded launch per documented launch variant for a release kit |

## 7. Checking your build against a release

- `"$B"/derived/derive.json` names the release the spec was made from (`from_release`) and lists every derived file that
  differs from that release's kit (`differs_from_release`). An empty list means that each layout and receipt you derived is
  byte for byte the release's. The release notes list what a newer tree changes on purpose.
- `core_public.py parity --out "$B"/core --core K` compares each core artifact with the one in K, the `core` folder of
  a released kit. It refuses unless that kit was sealed from the series you built (the series digest the kit's
  `stack/core.json` records). The core's own records are your build's statement; what ties your core to a release is
  that sealed digest, or a rebuild.
- Each folder's `derive.json` holds the sha256 of every file written there, and the runtime fingerprint they came from.
- The kit's own content digest (`stack/KIT-VERSION.json`, `content_sha256`) and the archive's sha256 (`SHA256SUMS` of the
  release) are what to compare with a release built from the same commit.
  `build.sh --check-reproducible` builds twice on different CPU counts and umasks and compares the two archives.

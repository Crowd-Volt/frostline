# CI

Run your app's Maestro flows and XCUITests on every pull request, on a GitHub-hosted arm64 runner. The Frostline
action installs Frostline, runs the tests, records one flow and comments on the pull request with the results.

- [The smallest workflow](#the-smallest-workflow)
- [No build yet, and no Mac](#no-build-yet-and-no-mac)
- [Build on macOS, test on Linux](#build-on-macos-test-on-linux)
- [Build once on Linux, test on several runners](#build-once-on-linux-test-on-several-runners)
- [React Native: the Mac builds once](#react-native-the-mac-builds-once)
- [A long XCTest suite: several devices, several machines](#a-long-xctest-suite-several-devices-several-machines)
- [An iPhone Duo in CI](#an-iphone-duo-in-ci)
- [Inputs and outputs](#inputs-and-outputs)
- [How long it takes, and caching](#how-long-it-takes-and-caching)
- [A self-hosted runner: always warm](#a-self-hosted-runner-always-warm)
- [Your own image: ready at boot](#your-own-image-ready-at-boot)
- [Agents in CI](#agents-in-ci)

## The smallest workflow

You already have an arm64 simulator build of your app (`MyApp.app`) and Maestro flows in your repository. No build yet?
[GitHub's Mac makes one](#no-build-yet-and-no-mac). To try this workflow before that, each release has `frostline-sample-paritylab-canon<build>.tar.gz` (for 0.6.0, `frostline-sample-paritylab-canon4.41.0.tar.gz`), a sample app with its flow.

```yaml
# .github/workflows/ios.yml
name: iOS
on: [pull_request, workflow_dispatch]   # workflow_dispatch: run it by hand from the Actions tab
permissions:
  contents: read
  pull-requests: write        # the results comment
jobs:
  ios:
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline@v0.6.0     # pin the commit SHA of the release you reviewed
        with:
          app: build/MyApp.app                # an arm64 simulator build
          flows: flows/                       # a Maestro flow file, or a folder run as a suite
```

From 0.6.1, a failed XCTest or Swift Testing test stands in the comment with its reason, and as an error on its line under *Files changed* (GitHub shows ten of one
step). The path that the build machine wrote is cut to the one in your repository, so check the repository out in the job that runs the tests. When XCTest
names no line, as for a tap on a button that is not there, the error stands where the test begins and says so. No token is needed for these errors: a
pull request from a fork gets them too.

## No build yet, and no Mac

GitHub's `macos-26` runners have Xcode. This workflow builds your app there once and keeps the build for you to download. It is
for an Expo project; the lines to change for other projects are below it. An empty Expo project (SDK 58) took 5 min 1 s on the
runner (MEASURED 2026-12-23), after 10 minutes of waiting for a free one.

```yaml
# .github/workflows/ios-build.yml
name: iOS build
on: workflow_dispatch         # run it by hand from the Actions tab, once this file is on your default branch
permissions:
  contents: read
jobs:
  build:
    runs-on: macos-26
    timeout-minutes: 45
    env:
      APP: MyApp              # your app's name, as `prebuild` writes it under ios/
      CONFIGURATION: Release  # Debug for a development build
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-node@v5
        with: { node-version: 22 }
      - run: npm ci
      - run: npx expo prebuild --platform ios
      - run: |
          xcodebuild build -workspace "ios/$APP.xcworkspace" -scheme "$APP" -configuration "$CONFIGURATION" \
            -destination 'generic/platform=iOS Simulator' ARCHS=arm64 CODE_SIGNING_ALLOWED=NO -derivedDataPath build
          tar -czf "$APP.tar.gz" -C "build/Build/Products/$CONFIGURATION-iphonesimulator" "$APP.app"
      - uses: actions/upload-artifact@v5
        with: { name: ios-build, path: "*.tar.gz" }
```

- **Expo:** `prebuild` needs a bundle identifier in `app.json`: `"ios": {"bundleIdentifier": "com.example.myapp"}`, inside `"expo"`.
- **Bare React Native, or an Expo project with `ios/` in the repository:** `- run: cd ios && pod install` instead of `prebuild`.
- **Swift:** no Node steps, and `-project MyApp.xcodeproj` instead of `-workspace` when you have no workspace.
- **Release or Debug:** a Release build carries its JavaScript, which is what tests need. To edit JavaScript live, add
  `expo-dev-client` to the project and build with `Debug` ([React Native](react-native.md#before-the-first-run)).

When it is done, fetch the build on the Linux machine and start it:

```sh
gh run download --name ios-build            # in your repository's folder; or download it from the run's page
frostline app add MyApp.tar.gz
frostline up MyApp
```

Anyone signed in to GitHub can download the artifacts of a public repository. macOS minutes cost more than Linux minutes in a
private one.

## Build on macOS, test on Linux

Most apps need Xcode to be built, so most repositories build on a `macos-26` runner and hand the build to the Linux job.
[ios-tests.yml](../canon/ci/examples/ios-on-linux/ios-tests.yml) is a complete workflow that does this: it builds
with `xcodebuild build-for-testing`, passes the build (encrypted in a public repository), and runs your XCUITests,
your Maestro flows, and a scripted agent drive on Linux. A sample app comes with it to try first.
[Its README](../canon/ci/examples/ios-on-linux/README.md) walks through it.

## Build once on Linux, test on several runners

With [Frostline's build tools](../buildkit/README.md) no Mac is in the workflow: one job builds the app and its tests with `build-for-testing`, and each
job of a matrix takes the products and runs one test target on a phone of its own. It needs release 0.6.0 or newer in both places.

```yaml
# .github/workflows/ios-tests.yml
name: iOS tests
on: pull_request
permissions:
  contents: read
  pull-requests: write        # the results comment
jobs:
  build:
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 60       # the first run compiles the tools; later ones take them from the cache
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline/buildkit@v0.6.0     # pin the commit SHA of the release you reviewed
        id: build
        with:
          sdk-url: ${{ secrets.IOS_SDK_URL }}       # your own copy of Apple's SDK with the XCTest files, see below
          sdk-sha256: ${{ vars.IOS_SDK_SHA256 }}
          accept-sdk-notice: true
          command: xcodebuild build-for-testing -project MyApp.xcodeproj -scheme MyApp -sdk iphonesimulator -derivedDataPath build
      - name: Pack the test products and the XCTest files
        env:
          KEY: ${{ secrets.IOS_ARTIFACT_KEY }}           # any long random string
          PRODUCTS: ${{ steps.build.outputs.xctest-products }}
          PLATFORM: ${{ steps.build.outputs.xctest-platform }}
        run: |
          set -euo pipefail
          mkdir bundle && ln -s "$PRODUCTS" bundle/Products && ln -s "$PLATFORM" bundle/Developer
          tar -C bundle -czhf - Products Developer | openssl enc -aes-256-cbc -pbkdf2 -pass env:KEY -out products.bin
      - uses: actions/upload-artifact@v5
        with: { name: ios-test-products, path: products.bin, retention-days: 1 }
  test:
    needs: build
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 30
    strategy:
      fail-fast: false
      matrix:
        target: [MyAppTests, MyAppUITests]
    steps:
      - uses: actions/download-artifact@v5
        with: { name: ios-test-products }
      - name: Unpack
        env:
          KEY: ${{ secrets.IOS_ARTIFACT_KEY }}
        run: |
          set -euo pipefail
          mkdir bundle && openssl enc -d -aes-256-cbc -pbkdf2 -pass env:KEY -in products.bin | tar -C bundle -xz
      - uses: crowd-volt/frostline@v0.6.0     # pin the commit SHA of the release you reviewed
        with:
          xctest-products: ${{ github.workspace }}/bundle/Products
          xctest-platform: ${{ github.workspace }}/bundle/Developer
          xctest-targets: ${{ matrix.target }}
          comment: false      # each job of the matrix would write over the last one's
```

- **The XCTest files.** Pack them beside the SDK, once: a folder that holds `iPhoneSimulator.sdk` and `tests`, and in `tests` the folders `Library` and `usr`
  of `Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer`. They are under the same agreement as [the SDK](../buildkit/docs/xcodebuild.md#on-a-runner-of-github-actions).
- **The artifact is encrypted** because it holds files of Apple's, and anyone signed in to GitHub can download the artifacts of a public repository. Pull
  requests from forks get no secrets, so the build stops there.
- **Upload the app or the test products** from a workflow, not the whole build folder: as with Xcode, it holds the plan of the build, with the environment that
  your scripts ran in.
- **Without `xctest-targets`** one job runs every target of the products, each as a row of its own in the results.
- **Several test plans** make several `.xctestrun` files. Give `xctest-products` the file that you mean instead of the folder.
- Each job installs Frostline, so a matrix saves time only when the tests take longer than [that](#how-long-it-takes-and-caching).

## React Native: the Mac builds once

From 0.1.0. A React Native or Expo release build carries its JavaScript. Give the action that build as `rn-shell` and your
project as `rn-project`, and it puts the pull request's JavaScript into the build on Linux
([`frostline rn push`](react-native.md#release-builds-without-a-mac)) and tests that app. The
Mac job runs only when native code changes.

```yaml
      - uses: actions/setup-node@v5
        with: { node-version: 22 }
      - run: npm ci
      - uses: crowd-volt/frostline@v0.6.0     # pin the commit SHA of the release you reviewed
        with:
          rn-shell: shell/MyApp.app           # Release, arm64 simulator, from a macOS job
          rn-project: .
          flows: flows/
```

A native change since the build (a native package, its version, a config plugin, `ios/`) stops the job with
`rn push: the project's native code changed since this shell was built (...): build a new shell on a Mac`. The build
records what it fits on its first push: keep the `rn-app` output and pass it as `rn-shell` in later runs. On an arm64
runner the action installs `qemu-user-static` to run React Native's x86-64 Hermes compiler, unless you pass `rn-hermesc`.

For live work against Metro, see [React Native](react-native.md). To see which screens a pull request changed, run the
base and the head with the [preview action](previews.md).

## A long XCTest suite: several devices, several machines

This needs release 0.6.0 or newer. One machine: `xctest-devices: 2` runs the XCTest suite on two devices at once ([how it is shared out](../canon/docs/TESTING.md#several-devices-several-machines)).
On 4 CPUs and 16 GB our own UI suite of 529 s took 302 s on two devices and 196 s on four; more gained little there.
Several: each job of a matrix runs one shard, and a last job puts them together.

```yaml
  test:
    runs-on: ubuntu-24.04-arm
    strategy:
      fail-fast: false                        # every shard has its say
      matrix: { shard: [1, 2, 3] }
    steps:
      - uses: actions/checkout@v5
      # ... fetch the build-for-testing products, the same ones in every job
      - uses: crowd-volt/frostline@v0.6.0
        with:
          xctest-products: Products
          xctest-platform: ${{ github.workspace }}/xctest/Developer
          xctest-shard: ${{ matrix.shard }}/3
  report:
    needs: test
    if: ${{ !cancelled() }}                   # also when a shard is red
    runs-on: ubuntu-latest
    permissions:
      actions: read
      contents: read
      pull-requests: write
    steps:
      - uses: crowd-volt/frostline/report@v0.6.0
```

No server shares the suite out: every job reads the same products and works out the same parts. So the report checks them. It is red, and says why, when
a shard left no results, when two jobs ran the same shard, or when the shards were not parts of one plan (other products, another N, other timings, or another release of Frostline on one of the runners).
Make `report` the required check of the branch. It writes one JUnit file, one comment, and a `summary.json` whose times share a later run out
evenly: keep it in the actions cache and pass it as `xctest-timings`, the same file to every shard. Flows are not sharded: give them a job of their own.

## An iPhone Duo in CI

From 0.6.0. The [iPhone Duo](compatibility.md#iphone-duo) folds, and your app moves from one screen to the other while it runs. Two lines
of the action test that. The phone runs an iOS 27.2 of its own, which is early:

```yaml
      - uses: crowd-volt/frostline@v0.6.0     # pin the commit SHA of the release you reviewed
        with:
          device-type: iphone-duo-closed      # starts closed; iphone-duo starts opened
          runtime: 27.2-duo                   # the iOS made for this phone, set up beside the default one
          app: build/MyApp.app
          flows: flows/fold.yaml
```

```yaml
# flows/fold.yaml
appId: com.example.myapp
---
- launchApp
- tapOn: Pancakes
- takeScreenshot: closed
- devicePosture: half        # closed, half or open: the app goes on, on the inner screen
- assertVisible: Ingredients
- devicePosture: open
- takeScreenshot: open
```

The recording shows the phone fold. XCUITests fold it with Xcode's own `XCUIDevice.shared.hinge`
([how](compatibility.md#iphone-duo)): give `xctest-products` and `xctest-platform` instead of `app` and `flows`.

- **Room and time.** The second iOS is about 9 GB more to download and about 23 GB more on the disk of every hosted job, so it suits a public
  repository's runner (4 vCPU, 106 GB free) and not a private one's (2 vCPU, 34 GB). We have not timed such a job yet. On a self-hosted
  runner you set it up once: `frostline setup --runtime 27.2-duo`.
- **Other phones too.** `device-type` alone runs the tests on any phone that `frostline device types` lists, on the default iOS. Each phone has
  its own artifacts and its own comment, so a matrix over `device-type` works.

## Inputs and outputs

| Input | Default | What it does |
| --- | --- | --- |
| `app`, `flows` | | run the flows against the app; a folder of flows is a suite with JUnit results |
| `rn-shell`, `rn-project` | , `.` | instead of `app`: put the project's JavaScript into this React Native release build and test that |
| `rn-entry-file`, `rn-hermesc` | | the entry the build used; a Hermes compiler for the runner |
| `xctest-products`, `xctest-platform` | | run `frostline test xctest` on the `build-for-testing` products, of Xcode or of [the build tools on Linux](#build-once-on-linux-test-on-several-runners): the folder, or its `.xctestrun` file when it has several |
| `xctest-targets` | all | the test targets to run, one a line; each has its own row in the results |
| `device-type` | `iphone-17` | the phone the tests run on, by a name that `frostline device types` lists |
| `runtime` | `26.5` | the iOS to run them on. `27.2` or `27.2-duo` (early) is set up beside the default one on every hosted job; `26.5` takes nothing more, so a matrix may name it |
| `record-flow` | the folder's first | with a folder of flows, the one to record |
| `devices` | `1` | devices a suite of flows runs on at once, 1 to 8 |
| `xctest-devices` | `1` | devices an XCTest target runs on at once, 1 to 8 |
| `xctest-shard` | | `I/N`: the part of the XCTest targets this job of a matrix runs |
| `xctest-iterations` | `1` | from 0.6.1: the most runs of a test that fails, 1 to 20: with 2 or more it runs again, and one that passes then is called flaky and does not fail the job |
| `xctest-coverage` | `false` | from 0.6.1: `true` writes which lines the tests reached, as `lcov.info` beside each target's results ([code coverage](../canon/docs/TESTING.md#code-coverage)). Takes `llvm-profdata` and `llvm-cov` on the runner |
| `xctest-timings` | | the `summary.json` of an earlier run, whose times share the test classes out |
| `record-seconds` | `30` | record one flow as an MP4; `0` turns it off |
| `comment` | `true` | post (and update) a results comment on the pull request |
| `review` | `false` | pack the recorded flow as a [review bundle](review.md) |
| `cache` | `true` | keep the downloaded kit in the actions cache |
| `import-from` | | your own copy of the iOS simulator runtime, instead of the download |
| `make-room` | `true` | on a GitHub-hosted runner, delete preinstalled SDKs until the install has the disk it asks for (36 GB); a runner that already has it deletes nothing. Its last resort is `docker system prune -af`, which also removes images an earlier step pulled |
| `install` | `true` | `false` uses a Frostline already set up on a self-hosted runner |
| `version` | the action's tag | the release to install |

Outputs: `result` (`passed` or `failed`), `recording-url`, `results-url`, `rn-app`. All of them: [action.yml](../action.yml).

## How long it takes, and caching

Every hosted job starts on a new machine, so each one installs Frostline: about 250 MB of kit (from the actions cache
after the first run) and Apple's 8.5 GB runtime (from Apple every time; caching it measured slower than downloading
it). MEASURED 2026-12-16 on a private repository's 2-vCPU, 7.7 GiB `ubuntu-24.04-arm` runner, kit 4.38.41, the sample
app and its 10-step flow on one device:

MEASURED 2026-12-21 on a public repository's 4-vCPU, 16 GiB `ubuntu-24.04-arm` runner, Frostline 0.2.0, the same
workflow as above with the sample app: the flow passed 5 min 51 s after the runner started (kit not cached) and
4 min 15 s (kit cached); the whole job took 6 min 37 s and 4 min 47 s. Most of the difference came from Apple's
download speed (2 min 14 s and 1 min 31 s) and the first launch (1 min 41 s and 1 min 03 s); the kit cache saved about
a second. The older numbers below are from a smaller private runner on an earlier build.

| | First run (kit not cached) | Second run (kit cached) |
|---|---|---|
| Whole job | 9 min 47 s | 7 min 47 s |
| Make room on the runner's disk | 56 s | 41 s |
| Install (Apple's download and check about 3 min 45 s of it) | 5 min 05 s | 4 min 51 s |
| Tests: the first launch (without the shared cache) and the flow | 3 min 28 s | 2 min 05 s |

The install skips the setup's first launch on a runner (`--no-prewarm`). With it, the install took 3 to 3.5 minutes
longer here, and the shared-cache build it starts cannot finish within the job. While that build runs, the job's first
launch was refused because the box was full. So the first `frostline up` of the job does that one-time work instead
(about 2 minutes here). With kit 4.38.42 the same two runs took 8 min 36 s and 9 min 37 s (Apple's download 3 min 01 s
and 2 min 38 s; tests 2 min 08 s and 3 min 03 s): the actions cache saves the kit's download, and the runner sets the rest. A public repository's runner has 4 vCPU and 16 GiB: there the first flow passed 7 min 18 s to 7 min 23 s
after the runner started, with or without the kit cached ([numbers](numbers.md#install), MEASURED 2026-12-18, Frostline 0.1.0). To skip the install on every run, use a self-hosted runner.

## A self-hosted runner: always warm

Install Frostline once on an arm64 machine with the [install](install.md#install-on-the-box-everyone), register it as a GitHub
runner for your repository, and set `install: false`:

```yaml
    runs-on: [self-hosted, linux, ARM64]
    steps:
      - uses: actions/checkout@v5
      - uses: crowd-volt/frostline@v0.6.0
        with:
          install: false
          app: build/MyApp.app
          flows: flows/
```

The job then starts at the tests. One 8-vCPU machine runs several jobs' devices at once
([numbers](numbers.md)). Only let trusted pull requests run on a machine you keep: Frostline is not a sandbox.

Without `install: false` the action installs Frostline itself. The runner then needs [`gh`](https://cli.github.com), the
GitHub CLI, which downloads the release. GitHub's hosted runners have it; a machine of your own may not.

## Your own image: ready at boot

A hosted runner installs Frostline on every job, and most of that time is Apple's runtime arriving. A machine started from
an image that already holds an installed Frostline skips all of it. Its first device is up within a minute of the VM.

[`canon/ci/examples/image/azure-image.sh`](../canon/ci/examples/image/azure-image.sh) makes one in your own Azure
subscription. Every step goes through `az vm run-command`, so no VM needs a public IP or an open port:

```sh
# once per release: a VM installs Frostline, builds the shared cache, and becomes an image version (about 20 minutes)
./azure-image.sh bake --group my-rg --gallery myimages --subnet "$SUBNET_ID"      # prints the image version's ID
# per job or per runner: a VM from that image
./azure-image.sh vm --group my-rg --image "$IMAGE_VERSION_ID" --name ci-1 --subnet "$SUBNET_ID"
./azure-image.sh run --group my-rg --name ci-1 -- frostline up ./MyApp.app
```

To put more in the image (your app, its toolchain, the GitHub runner), install Frostline on a VM yourself, add them, and
bake from it: `bake --group my-rg --gallery myimages --from my-vm`.

- **What is in the image.** The installed kit, the account that runs Frostline (`ci` by default), the sealed iOS runtime and
  its shared cache. It is a *specialized* image: every VM from it has that account and that state, and the same host name, machine ID
  and SSH host keys. That is fine for a VM that lives for one job; give a long-lived one its own
  ([install](install.md#cloning-an-installed-machine-private-account-only)).
- **Where iOS comes from.** The bake VM downloads Apple's iOS runtime from Apple, to that VM, as every install does
  ([Where does iOS come from?](install.md#where-does-ios-come-from)). Apple's software comes to you under Apple's terms,
  not ours, and Frostline never ships it. Keep the image in your own subscription.
- **What it costs, and how long it takes.** A bake takes 14 to 20 minutes and is billed as that VM's time plus the image
  version's storage (one replica of a 128 GB disk). A VM from the image showed its first device 82 to 105 s after it was
  created, against 7 to 10 minutes for a hosted runner on the same release
  ([numbers](numbers.md#ready-made-vm-image), MEASURED 2026-12-18, Frostline 0.1.0).
- **A CI runner from it.** Bake with the GitHub runner in the image, register each VM as a
  [just-in-time runner](../canon/ci/examples/README.md#trust-model) when it starts, and delete the VM after its job. Set
  `install: false` on the action. The trust rules of a self-hosted runner apply: only trusted pull requests.
- **Each new release** needs a new bake. The image keeps the kit it was made with.

## Agents in CI

After the action has installed Frostline, the runner has `frostline` and its MCP server. A step can run an agent
script against the app:

```yaml
      - run: |
          frostline up MyApp
          frostline run agent-smoke.js        # the same script an agent sends over MCP
          frostline down --all --wait
```

Containers only? [The container example](../canon/ci/examples/ios-on-linux/container/) runs Frostline in a
privileged Docker container.

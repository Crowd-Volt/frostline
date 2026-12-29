# iOS UI tests on a hosted Linux runner

| File | What it is |
| --- | --- |
| `ios-tests.yml` | the GitHub Actions workflow: copy it into your repository as `.github/workflows/ios-tests.yml` |
| `agent-smoke.js` | a scripted drive of the running app; keep it at your repository's root, or change the path |
| `sample/` | a one-screen SwiftUI app with one XCUITest, to try the workflow before pointing it at your app |
| `container/` | Frostline inside a privileged Docker container, for CI systems that run jobs only in containers |

## The action

The repository's root [action](../../../../action.yml) runs Frostline on an Arm64 Linux runner. It checks the CPU,
downloads one tagged kit (kept in the actions cache), checks both files against its release checksums, runs the
single-owner installer with sudo, then runs your tests and reports them:

```yaml
- uses: crowd-volt/frostline@v0.4.0            # or the full commit SHA of the tag you reviewed
  with:
    version: <release-tag>                  # not needed when the action's own tag is a release tag
    app: build/MyApp.app                    # the simulator build your flows drive
    flows: .maestro                         # a Maestro flow file, or a folder run as a suite
    devices: 1                              # GitHub runners boot one device at a time (below)
    xctest-products: build/Products         # xcodebuild build-for-testing output, with its .xctestrun
    xctest-platform: ${{ runner.temp }}/bundle/Developer   # your Xcode's XCTest files, for XCTest only
```

| Input | Default | What it does |
| --- | --- | --- |
| `flows`, `app` | | run the flows; a folder is a suite (`frostline test flow DIR --devices N`), with JUnit results |
| `xctest-products`, `xctest-platform` | | run `frostline test xctest` on the products |
| `xctest-targets` | the only one | the test targets to run, one a line, when the products have several |
| `record-seconds` | `30` | record one flow (the file, or `record-flow`, or the folder's first) as an MP4; `0` turns it off |
| `comment` | `true` | post the results and the recording link on the pull request, and update that comment on each run |
| `cache` | `true` | keep the downloaded kit in the actions cache |
| `install` | `true` | `false` uses the Frostline already set up on a self-hosted runner |
| `import-from` | | your own copy of the iOS runtime instead of the download |

These are the inputs this example uses; [CI](../../../../docs/ci.md#inputs-and-outputs) lists every input with its default.

Outputs: `result` (`passed` or `failed`), `recording-url`, `results-url`. The results also go to the job summary. A
pull request from a fork gets a read-only token, so its results stay in the job summary. The job fails after the
results are uploaded when a test failed. Use trusted code only: the tag and checksums share a trust source, so pin the
action to a reviewed commit and choose a trusted release.

## Use it

1. Copy `ios-tests.yml`, `agent-smoke.js` and `sample/` into your repository.
2. In a **public** repository, add the secret `FROSTLINE_ARTIFACT_KEY` (any long random string) before you push. The
   macOS job fails without it. A private repository needs no secret.
3. Push. The macOS job builds the tests (`xcodebuild build-for-testing`, Xcode 26.6 or later); the Linux job runs the
   action (the XCUITest, then `sample/flows`, recorded), then brings the app up and runs `agent-smoke.js`.
4. Point `XCODE_PROJECT` and `XCODE_SCHEME` at your app, write flows for its screens and rewrite `agent-smoke.js`.

Why the secret: the bundle that goes from the macOS job to the Linux job holds Apple's XCTest files, and a public
repository's artifacts can be downloaded by anyone signed in to GitHub, so it is encrypted there. Pull requests from
forks get no secrets, so in a public repository their runs stop at that step.

## What it costs

MEASURED 2026-12-02, alpha-4.38.10, on a private repository's runners (2 vCPU, 8 GiB `ubuntu-24.04-arm`), with the sample:

| Step | Time |
| --- | --- |
| macOS job: build and pack | about 30 s to 3 min |
| Linux: make room | 30 to 60 s |
| Linux: install, including 8.5 GB from Apple and a first launch | 7 to 8 min |
| `frostline test xctest` (one XCUITest; the first UI test of a run carries the setup) | about 3 min |
| `add`, `up`, agent drive | under 1 min |

Disk: what the install uses is in [numbers](../../../../docs/numbers.md#install). The runner ships with about 34 GB free; the workflow removes SDKs it does not use.

## Apple's files

The install downloads Apple's iOS simulator runtime onto the runner, and the XCTest files come from the runner's Xcode.
Never publish them: do not add them to a cache (`actions/cache` entries of a public repository are readable by forks),
to an artifact others can read, or to a container image.

Each run downloads the runtime afresh: 8.5 GB, about 3 minutes on GitHub's arm64 runner (the whole install about 4 1/2).
A cache would not help anyway: on the same runner, restoring the 8.1 GB pack from the actions cache and importing it took
over 8 minutes (measured 2026-12-14).

On GitHub's arm64 runner (2 vCPU and 7.7 GiB in a private repository) keep `devices` at 1. Every job starts on a fresh
machine, so each device boots without the shared cache, and two such boots at once took longer than one after the other
(measured 2026-12-15). A whole job, from install to the pull request comment, takes about 9 1/2 minutes there.

## With the import-only kit

The import-only kit does not download the runtime: the Linux job needs Apple's runtime from your own copy
(docs/install.md "Bring your own runtime"). The macOS runner's preinstalled iOS 26.5 is the universal variant, so it does not
match. In the macOS job, run `xcodebuild -downloadPlatform iOS -buildVersion 23F77 -architectureVariant arm64 -exportPath
"$RUNNER_TEMP/rt"`: about 3 min, MEASURED 2026-12-06 on a kit before 4.38.32. Put the export folder into the bundle (encrypted, as above: it is
Apple's), and add `--import-from "$RUNNER_TEMP/bundle/rt"` to the install step. That moves 8.5 GB between the jobs on
every run. A self-hosted runner imports once and keeps it.

## Agents

The runner now has `frostline` and its MCP server (`frostline mcp`): point your agent's MCP configuration at that
command. An MCP session has its own device, so the agent starts the app itself (`d.up("YourApp")`), then drives it with
`d.look`, `d.tap` and `d.expect`.

## A self-hosted runner

Skip "Make room". Install once into the runner's account and drop the install step from the job, or keep it: running the
installer again on a set-up box takes seconds. Follow [the trust rules](../README.md) before you let a pull request run
on a machine you keep.

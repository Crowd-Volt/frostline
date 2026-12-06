# iOS UI tests on a hosted Linux runner

| File | What it is |
| --- | --- |
| `ios-tests.yml` | the GitHub Actions workflow: copy it into your repository as `.github/workflows/ios-tests.yml` |
| `agent-smoke.js` | a scripted drive of the running app; keep it at your repository's root, or change the path |
| `sample/` | a one-screen SwiftUI app with one XCUITest, to try the workflow before pointing it at your app |
| `container/` | Frostline inside a privileged Docker container, for CI systems that run jobs only in containers |

## Use it

1. Copy `ios-tests.yml`, `agent-smoke.js` and `sample/` into your repository.
2. Push. The macOS job builds the tests (`xcodebuild build-for-testing`, Xcode 26.6 or later); the Linux job installs
   Frostline, runs `frostline test xctest`, then brings the app up and runs `agent-smoke.js`.
3. Point `XCODE_PROJECT` and `XCODE_SCHEME` at your app and rewrite `agent-smoke.js` for its screens.

A **public** repository needs one secret first, `FROSTLINE_ARTIFACT_KEY` (any long random string): the bundle that goes
from the macOS job to the Linux job holds Apple's XCTest files, and a public repository's artifacts can be downloaded by
anyone signed in to GitHub. A private repository needs no secret. Pull requests from forks get no secrets, so in a
public repository their runs stop at that step.

## What it costs

MEASURED 12-02 on a private repository's runners (2 vCPU, 8 GiB `ubuntu-24.04-arm`), with the sample:

| Step | Time |
| --- | --- |
| macOS job: build and pack | about 30 s to 3 min |
| Linux: make room | 30 to 60 s |
| Linux: install, including 8.5 GB from Apple and a first launch | 7 to 8 min |
| `frostline test xctest` (one XCUITest; the first UI test of a run carries the setup) | about 3 min |
| `add`, `up`, agent drive | under 1 min |

Disk: the install takes about 23 GB. The runner ships with about 34 GB free; the workflow removes SDKs it does not use.

## Apple's files

The install downloads Apple's iOS simulator runtime onto the runner, and the XCTest files come from the runner's Xcode.
Never publish them: do not add them to a cache (`actions/cache` entries of a public repository are readable by forks),
to an artifact others can read, or to a container image.

## With the import-only kit

The import-only kit does not download the runtime: the Linux job needs Apple's runtime from your own copy
(INSTALL.md "Bring your own runtime"). The macOS runner's preinstalled iOS 26.5 is the universal variant, so it does not
match. In the macOS job, run `xcodebuild -downloadPlatform iOS -buildVersion 23F77 -architectureVariant arm64 -exportPath
"$RUNNER_TEMP/rt"`: about 3 min, MEASURED 12-06. Put the export folder into the bundle (encrypted, as above: it is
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

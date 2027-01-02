# Frostline documentation

Start with [Getting started](getting-started.md). Everything else is grouped by what you want to do.

## Get started

| Page | What is in it |
|---|---|
| [Getting started](getting-started.md) | a machine, the install, your first device, your app, your agent |
| [Install](install.md) | requirements, what the install downloads, verifying by hand, your own runtime copy, updates, uninstall |
| [Known issues](../canon/docs/ALPHA-KNOWN-ISSUES.md) | what does not work yet |

## Use it

| Page | What is in it |
|---|---|
| [What you can do](features.md) | what Frostline does, by task, with an example and the limits |
| [Agents](agents.md) | MCP for Claude Code, Codex and Cursor; Code Mode scripts; the skill |
| [Watch and drive in a browser](view.md) | `frostline view`: every device live in one page; take one over from the agent and give it back |
| [Command reference](reference/cli.md) | every command's `--help` page, generated from the CLI |
| [Agent API reference](reference/agent-api.md) | every `d.*` call a script can make, with its type |
| [CI](ci.md) | the GitHub Action, building on macOS, caching, a self-hosted runner |
| [Review a run](review.md) | keep a CI run as named states: pictures, accessibility trees and clips |
| [Device conditions](../canon/docs/CONDITIONS.md) | a slow or missing network, a slower CPU |
| [Pull request previews](previews.md) | run the base and the head of a pull request, and see which screens changed |
| [Testing](../canon/docs/TESTING.md) | XCTest and XCUITest bundles, Maestro flows |
| [Appium](../canon/docs/APPIUM.md) | drive a device from an Appium or WebdriverIO suite |
| [Look at animations](features.md#look-at-animations) | step an app frame by frame, sharp pictures of every frame |
| [Time scale (deprecated)](../canon/docs/TIME-SCALE.md) | recording and tests under a slowed clock, and what replaces it |
| [React Native and Expo](react-native.md) | edit JavaScript and reload: your Metro and backends, carried to the device; release builds with no Mac |
| [Build on Linux](../buildkit/README.md) | `flb`, the build tools (alpha): build your project without a Mac, run its tests, make an `.ipa` |
| [The Frostline laptop client](laptop.md) | drive a box from your Mac or Linux laptop: install, routes, agents, login, updates |
| [One person or a team](team.md) | which one you need; add people, set limits; what is shared and how far people are separated |
| [The first hour](../canon/docs/ALPHA-QUICKSTART.md) | everyday commands |
| [Serving a box](../canon/remote/SERVE.md) | how the box's HTTPS service works, and its security rules |
| [App bundles](../canon/docs/INSTALL-CONTRACT.md) | what an app bundle needs; `.ipa` and `.xcarchive` |

## Know what to expect

| Page | What is in it |
|---|---|
| [What works](compatibility.md) | app kinds, iPhone, iPad and iPhone Duo, the iOS versions, known gaps, how close the screens come to a Mac |
| [Where does iOS come from?](install.md#where-does-ios-come-from) | what is downloaded from Apple, how it is checked, and what Frostline ships |
| [Numbers](numbers.md) | speed, density and install time, each with how it was measured |
| [Measure your own box](../canon/ci/examples/bench/) | the density bench |

## Run and maintain a box

| Page | What is in it |
|---|---|
| [Updates and rollback](../canon/docs/ALPHA-UPDATE.md) | move to a fixed release, or back |
| [The iOS runtime](../canon/docs/SETUP.md) | how setup gets and checks Apple's runtime; moving a prepared one |
| [Team boxes, inside](../canon/docs/ARBITER.md) | the arbiter: members, device limits, shared parts |
| [Security](../SECURITY.md) | what the installer changes, what runs as root, reporting a problem |

## Work on Frostline

| Page | What is in it |
|---|---|
| [Contributing](../CONTRIBUTING.md) | checks to run, commit style, what never goes in the repository |
| [Building the kit](../BUILDING.md) | build the kit yourself from this repository |
| [Developer overlay](../canon/docs/DEV-OVERLAY.md) | the format for your own build of parts of the kit; the installed command does not offer it |

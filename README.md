# Frostline

An experimental compatibility layer for running ARM64 iOS Simulator applications on Linux, using Darling and genuine, externally supplied Simulator frameworks.

The approach is similar to Wine: run the application in Linux processes and implement the operating-system interfaces it needs. It does not boot an iOS virtual machine.

Frostline is built agent-first: agents in VMs build, run, look at and test iOS apps with it. People are welcome to use it directly too.

## Status

Native loading, selected Objective-C and Foundation paths, UIKit initialization, and real Metro bundle transport have working experiments. Full Demoapp JavaScript execution, normal activation, display presentation, and touch input remain unqualified. Offscreen diagnostic captures are separate from an interactive display.

## Project layout

- [`runtime/`](runtime/): compatibility patches, focused probes, launchers, and input bindings.
- [`native-build/`](native-build/): Linux toolchain and native dependency build experiments.
- [`infra/`](infra/): lab infrastructure and setup notes.
- `.local/`: untracked orchestration, acquired inputs, caches, and evidence archives.

Source, patches, manifests, and selected measured results live in Git. Large inputs and run archives stay outside the published history. Supply SDKs, Simulator runtimes, and app artifacts separately; do not add them to Git.

## Working locations

The canonical Mac checkout is `~/projects/frostline`. The original T3 scratch path remains a compatibility symlink so existing process arguments and evidence references continue to resolve. Historical ARM lab paths and sealed outputs retain their original locations.

`main` is the publication branch. Local export branches are lab handoffs and may contain private runtime or application artifacts; do not publish all refs or mirror the local repository.

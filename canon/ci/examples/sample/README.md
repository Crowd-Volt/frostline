# The sample app

Try Frostline before you build an app of your own. Each release has `frostline-sample-paritylab-RELEASE.tar.gz`:
**ParityLab** (`dev.frostline.parity.lab`), our small fixture app ([its source](../../../valtools/paritylab/app/)),
built for the arm64 iOS simulator, plus its UI checks in two forms.

| File | What it is |
| --- | --- |
| `ParityLab.app/` | the app |
| `parity.yaml` | its checks as a Frostline flow: launch, open three tabs, open the alert page, and check each screen |
| `check.ts` | the same checks as a script, the way an agent runs them through MCP `execute` |
| `README.md` | this page |

The one-line install (`get.sh`) unpacks it into `~/frostline/frostline-sample-paritylab`; by hand,
`tar xzf frostline-sample-paritylab-*.tar.gz`. Then:

```sh
cd ~/frostline/frostline-sample-paritylab
frostline up ./ParityLab.app                      # install it and launch it
frostline run check.ts                            # prints "ParityLab sample: 4 checks passed"
frostline test flow parity.yaml --app ParityLab   # 10 steps, each one passed or failed
frostline down --all --wait
```

`check.ts` starts from the app's first screen; the flow relaunches the app, so it runs from anywhere.

## What is in the archive, and what is not

Nothing in the archive comes from Apple. ParityLab's iOS frameworks (UIKit, SwiftUI, WebKit and the rest) are the
ones in the iOS runtime your box downloaded from Apple during setup. Before a release ships the archive, a gate
(`canon/ci/sample_gate.py`) reads it against that runtime's pinned manifest. The gate fails when:

- any file is byte for byte a file of the runtime,
- the app links a library that neither the archive nor the runtime has,
- a library in the archive gives itself a system library's name.

ParityLab's XCUITest bundle is not in the archive. Like any XCUITest bundle, it needs XCTest's files from a Mac's Xcode,
and the runtime does not have them. To run it, build ParityLab and its tests on a Mac and use
`frostline test xctest` ([TESTING.md](../../../docs/TESTING.md)). The flow and the script above check the same screens
without a Mac.

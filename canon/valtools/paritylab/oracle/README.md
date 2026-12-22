# What ParityLab reported on Apple's Simulator

JSON only: receipts (what the app said about itself), step outcomes and times. No pictures, no Apple files.

| Folder | Steps | Runs |
|---|---|---|
| `mac-ios26.5-pilot` | `steps/pilot_v1.json` | 3. The pilot screens publish no receipt, so a step's `receipt` is the frame and label of every ParityLab element in the Mac's accessibility tree (`extract_pilot.py`) |
| `mac-ios26.5` | `steps/wave2_v1.json` (and the pilot's outcomes) | 3 |
| `mac-ios26.5-wave3/p0` | `steps/wave3_v1.json` | 3 |
| `mac-ios26.5-wave3/p1` | `steps/wave3_p1_v1.json` | 3 |

`as-built/<probe>.json` is the first recording. `fixed/<probe>.json` replaces it for a probe whose steps or screen had a bug
that the Mac showed. Every run has its steps in order, each with `ok`, `step_ms` and the parsed `receipt`.

**How they were made.** The app's own XCUITest harness (`app/ParityLabHarness`) on macOS 27.2.1, Xcode 27.2, an iPhone 17 Pro
simulator with iOS 26.5 (23F77), UTC, light, a 9:41 status bar, hardware keyboard off. `extract_oracle.py OUT CAPTURES...`
reduces the harness's captures to these files.

**Known differences of the recordings themselves**
- Region: the pilot was launched as en_US. For the others nobody set it, and the one probe that reports it (`rtl-mirroring`)
  says `en_IN`. The check runs the device as en_US. A value that depends on the region would show as a gap.
- `mac-ios26.5-pilot` was made with an older build of the app, whose `stack-wrap` screen gave its UIKit rows no height. The app
  now does, so 18 of that probe's fields differ from the recording and are listed as gaps. The older build, run on Frostline,
  has the Mac's frames on that screen (13 of 13 elements, measured 2026-12-22).
- `location-sim` does not pass on the Mac without a simulated location, so it is never gated.

A new recording needs a Mac: run the harness three times with the same steps, reduce it, and measure the floor again.

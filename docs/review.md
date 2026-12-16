# Review a run in the browser (preview)

An agent's run is more useful when a person can see it. Frostline keeps each run as a **review bundle**: the named
states the flow reached (for example *Success*, *Empty*, *Error*, *Open sheet*), a picture and the accessibility tree
of each, a short clip of how it got there, and the steps that led to it.

A person opens the bundle in a browser and flips between the states. No device runs for that: the page reads files.
From any state they can press **Take over from here** and get a live device at that exact state, then tap and type in
the browser.

![Review states, then take over a state on a live device](assets/review-takeover.gif)

## What it costs

MEASURED on an 8-vCPU Azure VM, kit 4.38.41 with `frostline live`, ParityLab:

- Take over to a live device: p50 403 ms, p95 625 ms (N=24). The server keeps a paused copy of the device at each
  state and thaws it; with no copy ready it replays the run's steps instead, which takes longer, and says so.
- A tap or swipe in the browser to the first changed pixel: p50 88 ms, p95 131 ms (N=20).

## Status

| Part | Status |
|---|---|
| Name states in a flow (each `takeScreenshot` step is a state) and pack the run as a bundle | in the [action](ci.md) (`review: true`) |
| The bundle format | [review/FORMAT.md](../review/FORMAT.md) |
| The browser reader and the take-over server | runs on our own network today; not in a release yet |
| `frostline live` (a held live session: frames out, touches in), which take-over uses | in the kit |

The reader and the take-over server will ship once they are ready to run on any network. Until then, a run's
bundle is an artifact of the action that you can open and keep.

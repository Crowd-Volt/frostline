# Review a run

A green check says that a flow passed. It does not show what the screens looked like. The [GitHub Action](ci.md) can
keep a run as a **review bundle**: the states the flow reached (*Empty*, *Error*, *Success*), and for each one its
picture, its accessibility tree, a short clip of how it got there and the steps that led to it.

To ask what a change did to the app, give both builds to `frostline review`: [Review a change](features.md#review-a-change).

## Make one

1. Name the states in your Maestro flow. Each `takeScreenshot` step is one state:

   ```yaml
   appId: com.example.myapp
   ---
   - launchApp
   - assertVisible: "No messages"
   - takeScreenshot: Empty
   - tapOn: "New message"
   - assertVisible: "To:"
   - takeScreenshot: Compose
   ```

2. Turn it on in the [workflow](ci.md#the-smallest-workflow), with `review: true`:

   ```yaml
   with:
     app: build/MyApp.app
     flows: flows/messages.yaml
     review: true
   ```

The action uploads the bundle as a workflow artifact named `frostline-review-bundle-JOB-ATTEMPT`. With a folder of
flows, one flow is recorded: the first, or the one `record-flow` names.

## What is in it

Plain files, so any tool can read them:

| File | What it is |
|---|---|
| `bundle.json` | the states, the steps between them, the app, the commit, and where a broken run stopped |
| `cp/<state>.png`, `.jpg` | the screen at that state |
| `cp/<state>.tree.json` | its accessibility tree |
| `clips/<from>--<to>.mp4` | how the app got from one state to the next |
| `broke/screen.png` | the screen a broken run left |
| `SHA256SUMS` | a checksum for every file |

A run that breaks still makes a bundle. It names the step that failed, the error and the labels that were on the screen.
Evidence that should be there and is not is listed under `missing`. The whole format: [review/FORMAT.md](../review/FORMAT.md).

**Limits.** A bundle holds pictures and the text on your screens: anyone who can read the workflow run can download it,
so use test accounts. The action's `review-url` input names a review server of your own; none is in a release yet.

## Compare a pull request with its base

[Pull request previews](previews.md) run the flow at the base commit and at the head, each as a bundle, and publish a
page of the states that were added, removed or changed.

## Preview: opening a bundle in the page

`frostline view` shows every device of your account in a browser, to watch and take over ([view.md](view.md)). Opening a bundle in that page, flipping between its states and pressing **Take over from here** to
get a live device at that exact state is not in a release yet.

![Review states, then take over a state on a live device](assets/review-takeover.gif)

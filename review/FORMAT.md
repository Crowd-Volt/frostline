# Run bundle format `frostline.review/1`

A run bundle is the evidence one flow run leaves behind. A browser reads it with no device. Any runner can write it: the Linux lab, a GitHub runner, or later a Mac. The format is plain files: PNG, JPEG, MP4 and JSON. No database and no binary index.

A bundle is **immutable**. Its id is the first 16 hex digits of the SHA-256 of `SHA256SUMS`, and `SHA256SUMS` lists every other file. A reader or server that finds a mismatch refuses the bundle.

## Layout

```
<bundle-id>/
  bundle.json                 the index (below)
  SHA256SUMS               "<sha256>  <path>" per file, sorted by path; bundle.json included
  cp/<id>.png              full-resolution capture of the checkpoint (device pixels)
  cp/<id>.jpg              display copy, 720 px wide at most, quality 82
  cp/<id>.thumb.jpg        thumbnail, 180 px wide at most
  cp/<id>.tree.json        accessibility tree (below)
  broke/screen.png         the screen a broken run left (full resolution), with broke/screen.jpg and broke/screen.thumb.jpg
  clips/<from>--<to>.mp4   H.264 clip of the transition into checkpoint <to> (optional)
```

`<id>` matches `[a-z0-9][a-z0-9-]{0,47}`.

## `bundle.json`

```json
{
  "format": "frostline.review/1",
  "created": "2026-12-15T21:04:11Z",
  "title": "ParityLab states",
  "app":      {"name": "ParityLab", "bundle_id": "dev.frostline.parity.lab", "digest": "sha256:…"},
  "source":   {"repo": "owner/app", "revision": "9c7da19d2", "label": "main", "base": {"revision": "4f0e1aa…", "run": "49839668592"}},
  "fixture":  {"name": "paritylab-states", "version": "1"},
  "viewport": {"w": 1206, "h": 2622, "scale": 3, "device": "iPhone 17"},
  "kit":      {"version": "4.38.41", "digest": "sha256:…"},
  "runner":   {"kind": "frostline-linux", "host": "runner-1", "driver": "frostline test flow", "flow_ok": false},
  "flow":     {"file": "states.yaml", "steps_total": 34, "steps_run": 17, "result": "broken",
               "declared": [{"id": "home", "label": "Home", "step": 3}, {"id": "sheet", "label": "Sheet", "step": 19}],
               "broke_at": {"step": 17, "cmd": "tapOn", "target": "Podcast", "error": "tapOn: no visible element matches {'text': 'Podcast'}",
                            "image": "broke/screen.png", "view": "broke/screen.jpg", "thumb": "broke/screen.thumb.jpg",
                            "visible": ["Welcome", "Let's go!"]}},
  "checkpoints": [
    {"id": "home", "label": "Home", "t_ms": 0,
     "image": "cp/home.png", "view": "cp/home.jpg", "thumb": "cp/home.thumb.jpg", "tree": "cp/home.tree.json",
     "anchor": {"labels": ["Pilot v1 Probes"], "dhash": "c3e1f0…"}}
  ],
  "actions": [
    {"i": 0, "t_ms": 1840, "verb": "tap", "target": {"label": "Sheet Detent"}, "point": [201, 640],
     "into": "sheet", "safe": true}
  ],
  "transitions": [
    {"from": "home", "to": "sheet", "actions": [0], "clip": "clips/home--sheet.mp4", "clip_ms": 1320}
  ],
  "missing": [
    {"what": "clip", "to": "error", "why": "the run had no native recording for this step"}
  ]
}
```

Rules:
- `checkpoints` are in run order. The first one is where the run starts. `t_ms` counts from the start of the run.
- `actions` are in run order. `into` names the checkpoint that the action leads toward. Replaying `actions` in order from a fresh launch reaches every checkpoint.
- `point` is in device points (not pixels). `target` holds whatever selected the element: `label`, `id` or `text`.
- `verb` is one of `tap`, `type`, `swipe`, `key`, `wait`, `launch`, `open-url`. `type` carries `text`, unless `secret: true`, in which case the text is never written and the action cannot be replayed.
- `safe: false` marks an action that writes to a real backend (purchase, send, delete). Take over never replays past it.
- `anchor` marks the state: take over asserts every label in `labels` at it (the replay flow's `assertVisible` steps), and core's `up --state` checks them before it hands a live device to a person. `dhash` is the 64-bit difference hash (hex) of the recorded screen, for readers; a paused copy is checked against its own screen at pause time.
- `source.run` (optional) is the number of the workflow run that recorded the bundle.
- `source.base` (optional) names the run a pull request's states are compared with: the base commit and the workflow run whose
  review bundle holds its states. The comparison writes its result as `diff.json` beside the bundle.
- `missing` lists evidence that the run should have had but did not. Readers show it; they never hide a gap.
- `flow` is the flow's own record:
  - `declared` lists the states the flow file names, read before the run: each top-level `takeScreenshot` step, its id, label
    and step number (as `frostline test flow` numbers top-level steps). Every checkpoint is a declared state; a declared state
    with no checkpoint is one the run never reached. A diff calls a state removed only when the head flow no longer declares it.
  - `steps_total` is the flow's top-level steps, and `steps_run` the ones that ran, the failed one included.
  - `result` is `passed` or `broken`. A broken run has `broke_at`: the top-level `step` and its `cmd` and `target`; `at`, the
    nested step (`29.1`) when one inside a `runFlow` failed, whose command and error these are then; the `error`; the screen it
    left (the flow's failure picture, else the last step it observed); and `visible`, the labels on it.
  - A run that broke before its first state is still a bundle: it has no checkpoints.
  - When the flow file cannot be read before the run (a shape other than one command per list item, or its steps do not match
    the ones the run reported), `declared` lists the states the run reached and `missing` says so.
  - A bundle without `flow` (written before 2026-12-16) declares the states it reached; its run passed unless
    `runner.flow_ok` is false.

## Accessibility tree (`cp/<id>.tree.json`)

```json
{"w": 402, "h": 874, "rows": [{"label": "Load", "role": "button", "c": [201, 640], "f": [150, 620, 102, 40]}]}
```

`w` and `h` are in points. `c` is the element's centre and `f` its frame `[x, y, w, h]`, both in points. These are the same rows as an observe folder's `NNN.json`, so the reader from the December 15 audit reads them unchanged.

## Index of runs (served, optional)

A server may publish `/runs.json` listing the bundles it holds, newest first:

```json
{"runs": [{"id": "5f1c…", "title": "ParityLab states", "app": "ParityLab", "revision": "9c7da19d2", "created": "…", "checkpoints": 6}]}
```

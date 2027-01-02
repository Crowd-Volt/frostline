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

# The one answer `frostline.review-moment/1`

`pr/moment.py EVIDENCE` reads the evidence of `pr/play.py` ([pr/README.md](pr/README.md)) and writes one JSON object for whoever shows a change to a person: was the
change reached, the one step where the two versions part, what else differs in order of harm, what was not checked. It is no part of the sealed evidence and can be made again from it.

```json
{
  "format": "frostline.review-moment/1",
  "state": "changed",
  "reached": {"known": true, "yes": true, "marks": 12, "ran": 9, "never": [{"file": "src/cart.tsx", "line": 40, "in": "EmptyCart", "code": "return <Empty />"}], "uses": false, "stopped": null},
  "changes": [{
    "id": "f1-s3", "kind": "place", "harm": 2, "asked": "Back from Pay returns to the cart",
    "flow": {"key": "01-pay-and-back", "name": "Pay and back", "file": "flows/pay.yaml"},
    "step": 3, "way": [{"verb": "tap", "label": "Pay", "frame": [16, 700, 370, 50], "point": [201, 725], "screen": 1}],
    "act": {"verb": "tap", "label": "Back", "frame": [16, 62, 44, 44], "point": [38, 84], "screen": 2},
    "before": {"place": "/home", "title": "Home", "picture": "flows/01-pay-and-back/pictures/b3.png"},
    "after": {"place": "/cart", "title": "Cart", "picture": "flows/01-pay-and-back/pictures/a3.png"},
    "part": {"before": null, "after": null},
    "says": "After “Back” the new version goes to Cart. The old one goes to Home.",
    "with": ["“Total” is new."], "also": [], "plays": {"before": 4, "after": 2}
  }],
  "set_aside": [{"what": "A flash on the way to “Cart”", "why": "the old version does it too", "flow": "01-pay-and-back", "step": 1}],
  "not_checked": ["Dark mode"],
  "flows": {"played": 3, "through": 2}
}
```

- `state` is the first that holds: `broke` (the new version ends, shows an error, or cannot finish steps that the old one finishes), `changed` (the two part somewhere), `not_reached`
  (the changed code ran in no play, or nothing got far enough to tell), `part` (nothing a person sees differs, and only some of
  the changed places ran, or only places that use what changed, or neither version got to the end of any steps in which they ran: nobody looked at the others, and the change may show there), `same` (all of it ran, or nobody can tell, and nothing a person sees differs), `none` (there is no evidence to read).
  A change that was not reached is `not_reached` also when something else differs: then `changes` is empty and the rest is in `set_aside`.
- `reached.known` is false when nobody can tell: the app was not marked. `marks` are the places the change wrote and `ran` those that ran in the new version in any play; `never` names up to
  twenty of the others. `stopped` is `{"flow", "step", "label", "says", "side"}` of the nearest flow that did not get to its end; `side` is
  `before`, `after` or `both`. `uses` is true when only places ran that use what changed (marks whose `why` begins with `uses `): the change itself has no line that runs, so nothing differing there does not say that it was looked at.
- `changes`, the worst first, one for each cause. `kind` is one of `crash`, `error`, `dead` (a control that does nothing), `stuck` (the steps cannot go on; where they only miss words on a page that is as full as the old one, that is `gone`), `place` (another page comes), `only_new`
  (the old version cannot get here), `gone`, `new`, `text`, `look`, `moved`, `motion`, `slower`. `harm` is 0 for the worst and 9 for the least. `asked` is the sentence of the pull request that asks for it, or null.
- `step` is the place of the screen in the flow's `review.json`. `act` is the input that led to it, null when it is the first screen; `way` are the inputs before, the link that opened the page first.
  `label` is the thing's own words on the screen, never an id; it is empty when it has none, and `frame` and `point` (in points) say where it is.
- `before` and `after` are the two ends of that step; one is null when that version never came there. `picture` is a file of the evidence. `place` is the name that the app gives its page
  (`--place PREFIX`, the beginning of a label that holds it), null when it has none.
- `part` is the box of what differs on each side, null when it is the whole screen. `with` are other differences of the same cause, `also` the other flows that show the same.
- `sometimes` are things that the pull request's title names and that differ now and then, on the way after the changed code ran, where the old version also differs from itself: a change to something that came and
  went looks like this. No finding, and worth a look.
- `set_aside` is what was seen and is not the change's doing, each with the reason. Nobody has to read it, and it is never dropped without a word.

## What an app can say about itself

- **What ran.** A line `frostline-ran: NAME NAME` in the app's JavaScript log (`nativeLoggingHook('frostline-ran: a', 2)`, or `console.warn` where the build keeps it; less than a warning is not kept) or in its system log (the phone is started with `--app-logs`, and that log is read whole after the play) is no error. `review.json` has it as `ran`: for each screen the
  names that ran on the way to it, in any play of the new version; a play has each name once, where it was heard first, and `...` as the last when there were more than fit, so that a missing one says nothing. `--marks MARKS.json` (`{"marks": [{"id", "file", "line", "in", "code"}], "whole": true}`) says what the names stand for; `whole` says that every line of
  the change that can run has a mark. `"sign": "on"` names a word that the app logs every few seconds: when it was never heard, `reached.known` is false and nothing is called unreached. With `whole`, a difference that shows before any of them ran is not the change's doing.
- **Where it is.** An element whose label begins with the `--place` prefix names the page: `place:/cart`.

## What earlier runs said

`play.py --memory DIR` keeps a file for each flow: what came and went by itself on the old version, with its dates. A difference that two earlier runs saw the old version
make by itself is set aside, with that reason, also when chance shows it twice on the new version and never in four plays of the old one. A crash, an error, a dead button, a stop and a slower page never are.
What the new version did in one play and not in another is not kept, since a fault may look so. What nobody saw for 30 days is forgotten.

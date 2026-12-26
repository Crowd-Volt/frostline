# preview: a pull request's states against its base's, by tree hash

`diff.py` compares two **state sets** and writes a static page of what changed. The preview action
([docs/previews.md](../../docs/previews.md)) runs it on the review bundles of a pull request's base and head. It reads files
only, runs on any machine with Python 3, and never needs a device.

```
diff.py --base DIR --head DIR --out OUT [--ignore REGEX]... [--title T] [--pr-url URL] [--run-url URL] [--repo-url URL]
```

For one app on several devices, give `--base` and `--head` once for each device: the first `--base` belongs to the first `--head`.

`OUT` gets `index.html` (one page, no script, nothing from the network), `assets/` (its pictures), `diff.json` and `summary.md`.

## A state and its key

A state is one screen of the app: its accessibility tree, its picture, its name (the flow's `takeScreenshot` id, when a flow
named it) and the inputs that reached it. Its **key** is the first 16 hex digits of the SHA-256 of its *normalised* tree
(`states.py`):

- **Left out:** the status bar, the radio and battery rows, and a list's scroll indicator (`Vertical scroll bar, 2 pages`: in
  the tree for a second or two after any scroll). The status bar is the rows whose centre is above 59 pt on an upright phone
  and above 29 pt on an iPad, upright or on its side. A phone on its side shows none. The tree's own `w` and `h` say which
  it is. The system keyboard's keys become one row, `keyboard "shown"`: whether a keyboard is up counts, but its keys vary by
  machine (one runner shows a Dictate key, another does not).
- **Replaced by a token:** clock times (`4:29 PM`), dates (`2026-12-21`, `Dec 3, 2026`, `3/12/26`), weekdays, ISO
  timestamps, relative times (`5 min ago`, `yesterday`, and a feed's `22s`, `3m`, `1h` or `now` when it is the whole
  label or a whole piece between dots), UUIDs and hex ids of 12 or more digits, and what each `--ignore`
  pattern matches. Such a text is never a change, but it is never dropped in silence either: see
  [What is not counted](#what-is-not-counted).
- **Rounded to a 4 pt grid:** each row's centre and size. Smaller jitter keeps the key, but a moved row changes it. A row
  whose label had a token put in keeps only its line: the text that changed by itself also changed its width, so its centre
  across and its width are left out (`route=tabs#9` and `route=tabs#10`, right-aligned, sit 4 pt apart).
- **Kept, in reading order:** role, label, value and position.

Two runs of one build give one key per state. A text or layout change gives another key.

## What lies under a sheet

An open sheet leaves the screen below it in the tree, so a change to that screen would count again on every sheet over it.
A tree has no order from front to back, and a row's place alone proves nothing. `cover.py` asks the run's own pictures. An
earlier screen of the same run is *under* a state when the state's tree still holds its rows (95% or more), each at its place,
and what that screen drew says the rest:

| what the state's picture has of it | then |
|---|---|
| nothing, and the picture is plain where it draws nothing itself | **covered**: its rows are left out of this comparison, and the page says so. That screen's own comparison has them |
| pieces of it, as they were, dimmed or inverted | **in sight**: every row counts |
| not clear | every row counts |

So a sheet that leaves part of the screen in sight sets nothing aside, and the rows it does cover count too: a row has no
size in a recording, so nothing says which of them are covered whole. When a screen is covered on one side and in sight on the
other (the sheet turned see-through, got shorter or is gone), its rows are left out of the covered side only. The state is
`changed` even when both trees are equal, and the page says which side covers.

It needs the lower screen as an earlier checkpoint in both runs, and the PNG pictures (`image`). Frosted glass, a sheet with a
photo or a pattern, and a bundle with JPEG pictures only are "not clear".

## How two sets are compared

States pair up, in this order:

1. By name: the same checkpoint id in both flows.
2. By key: the same tree under another name, or two unnamed (crawled) states.
3. By the most rows in common (role and text, not position): at least half of the larger tree. Two named states with
   different names never pair this way.

| class | when |
|---|---|
| `unchanged` | a pair with one key |
| `changed` | a pair with two keys: the page says in words what became of its texts, and shows both pictures and the diff of the normalised trees |
| `added` | only the head has it |
| `removed` | only the base has it, and the head's flow no longer declares it |
| `not-reached` | the base has it, the head's flow declares it, and the head's run broke first |
| `not-reached-base` | the head has it, and the base's run broke before it |

A head flow that broke is listed first, with its step, command, target, error and the screen it left, and the verdict is
`broken`. A base that broke while the head passes is `fixed`.

## What is not counted

A token hides a real change too: a button that went from `30s` to `60s` reads `<ago>` on both sides. So the page names, in one
quiet line per screen, the rows that are the same on both sides but for what a token stands for:

> 2 rows differ only in an age or a time and are not counted: “30s” → “60s”, “4:47 PM” → “4:50 PM”.

They never make a state `changed`. The line names three texts and gives the rest as a number; `diff.json` has them all, as a
state's `not_counted`: `{"rows": 2, "kinds": ["an age", "a time"], "texts": [{"before": "30s", "after": "60s", "rows": 1}, …]}`.
A row that also moved or changed otherwise is in the tree diff, with its token, and not in this line.

## `diff.json` (`frostline.preview-diff/1`)

`normalise.status_bar_pt` is a list when the screens do not all have the same one (an app that turns on its side, or two devices).

With several devices (`--base` and `--head` given once for each) `sentence` and `verdict` are for all of them, `summary` is their sum,
and there is one more field, `devices`: `[{"name": "iPhone 17", "verdict", "sentence", "summary", "base", "head"}, …]`. Each entry of
`states` and `broken` then has a `device`, one of these names. `base` and `head` at the top are the first device's.

```json
{"format": "frostline.preview-diff/1", "verdict": "changed", "sentence": "Changes 1 screen. 2 unchanged.",
 "summary": {"added": 0, "removed": 0, "changed": 1, "unchanged": 2, "not-reached": 0, "not-reached-base": 0},
 "base": {"source": "bundle", "revision": "…", "states": 3}, "head": {"source": "bundle", "revision": "…", "states": 3},
 "normalise": {"status_bar_pt": 59, "grid_pt": 4, "tokens": ["ago", "date", "id", "time", "timestamp", "weekday"], "ignore": []},
 "broken": [],
 "states": [{"class": "changed", "label": "Welcome",
             "base": {"name": "welcome", "key": "a021c29f8989fd5e", "step": "15", "into": ["tap Tap to log in!"], "rows": 7},
             "head": {"name": "welcome", "key": "5e0c…", "…": "…"},
             "under": [{"screen": "Home", "base": "covered", "head": "shows", "rows": {"base": 44, "head": 49}}],
             "similarity": 0.857, "text": {"added": ["…"], "removed": ["…"]}, "tree_diff": ["@@ -1,4 +1,4 @@", "-text \"…\" @200,376", "+…"]}]}
```

## The state-map seam

The crawler (`review/map/map.py crawl`, its format in [../map/MAP-FORMAT.md](../map/MAP-FORMAT.md)) can stand in for the
flow on either side. `states.load` takes a folder that holds `map.json` instead of `bundle.json`. The crawler's nodes carry
more than this reader needs (scenes, scroll, edges' transitions); the part it reads:

```
map/
  map.json
  nodes/<key>.tree.json     {"w": 402, "h": 874, "rows": [...]}: the rows of FORMAT.md's tree
  nodes/<key>.jpg           the node's picture
```

```json
{"format": "frostline.map/1", "app": "HelloWorld", "revision": "9c7da19…",
 "nodes": [{"key": "fb84c7fb54acac23", "name": "login", "tree": "nodes/fb84c7fb54acac23.tree.json", "view": "nodes/fb84c7fb54acac23.jpg"}],
 "edges": [{"from": "fb84c7fb54acac23", "to": "a021c29f8989fd5e", "input": {"verb": "tap", "target": {"label": "Tap to log in!"}, "point": [201, 600]},
            "ok": true}]}
```

- A node's `key` names it in `edges` and in its file names. `diff.py` recomputes each key from the node's tree with
  `states.norm_rows` and `states.tree_hash`. A crawler that calls the same two functions writes the same keys, so a map and
  a flow bundle of one build agree.
- `name` is optional: a crawled node with no name pairs by key, then by rows in common.
- `input` takes the action fields of FORMAT.md (`verb`, `target`, `point`, `text`). An edge with `ok: false` failed on
  replay, and the diff lists it as a broken step.
- A map against a map, a map against a bundle, or a bundle against a bundle: the diff is the same code.
- A map crawled with `--ignore` patterns lists them in `map.json` (`key.ignore`); give `diff.py` the same `--ignore`.

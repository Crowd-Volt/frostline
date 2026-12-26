# State map format `frostline.map/1`

A state map lets a page play an app without a device. Each node is a screen as the scene stream draws it, and each edge is
an input with the scene records of its transition. A page needs a device only for a miss: an unmapped control, a text
field's submit, or content the map cannot hold. For a miss it thaws a frozen copy of the app at the current node.

`map.py crawl` writes the folder (`python3 review/map/map.py crawl APP --out DIR [--budget 10m] [--from-map OLD]`). `play.py`
is what a page does with it. The map builds on the review bundle (`review/FORMAT.md`, `frostline.review/1`): it uses the
same tree rows, the same `SHA256SUMS`, and the same **screen key**, so a crawled map and a flow's bundle name a screen alike,
and `review/preview/diff.py` compares one with the other.

## Layout

```
<map>/
  map.json                       the index (below)
  SHA256SUMS                     "<sha256>  <path>" for every other file, sorted by path
  nodes/<key>.tree.json          the node's tree at rest: {"w", "h", "rows"}, the rows a flow's observe step writes, each
                                 also with "id" (accessibility id), "button" and "size" where look's labels name them
  nodes/<key>.scene              the node's scene: the records a page needs to draw it, images left out
  nodes/<key>.png                its picture (not with --no-pictures), for a diff page
  edges/<from>--<to>--<i>.scene  the transition: the scene records from the input until the screen settled, images left out
  assets/<hash>.png              every image the scenes name, once (the RAWIMAGE hash of FLS1 §6)
```

## The key

A node's `key` is `review/preview/states.py`'s `tree_hash(norm_rows(rows))` of its tree at rest: the status bar left out
(as high as a screen of the tree's `w` and `h` has it: 59 points on an upright phone, 29 on an iPad, none on a phone's side),
clock times, dates and relative times replaced by tokens, the system keyboard reduced to one row, centres and sizes rounded
to a 4 pt grid. The rows come from `frostline look --only all --all-labels --json` with their `ref` dropped. These are the
rows a flow's `--observe` step writes (`canon/stack/tools/frostline_core.py` `observe`), so a bundle's checkpoint and a
crawled node of one screen have one key. This was MEASURED on ParityLab, kit 4.38.48: home, Tabs and Inbox gave the same keys
both ways. `review/tests/test_map.py` holds those recorded screens and diffs a crawl of them against a bundle.

The key keeps positions, so a scrolled list would get another key. A map does not make a node for each scroll offset. It
keeps the list's scroll inside the node (below).

## A list's scroll is part of its node

The crawl drags each node's list down, one slow drag at a time (a drag that stops before it lifts, so the list does not
coast), until the list stops moving. Between two screens, the rows that moved show how far it went. The rows that never
moved are fixed (a title, a tab bar). Then it scrolls back to the top. The node's `scroll`:

```json
{"range": [0, 646.4], "steps": [290.1, 290.0, 66.3], "drag_pt": 300, "slop_pt": 9.9,
 "fixed": [{"role": "button", "label": "Home", "c": [46.8, 87.2]}],
 "content": [{"role": "button", "label": "Restore", "id": "parity.route.restore", "c": [331.7, 1494.6]}]}
```

`content` holds every row the list showed, in content points (`y` plus the offset it showed at). A page holds a place: a
node and an offset in `range`. It scrolls the drawn layer itself (`review/live/scene/scroll.js`), and maps a tap at screen
`(x, y)` to the content row at `(x, y + offset)`. A control the list revealed is an edge of the same node, and its `input`
has `"scroll": OFFSET`. Replaying it drags until the control shows, then taps it where it is.

## `map.json`

`key.status_bar_pt` is a list when the app turned the screen on the way, such as `[0, 59]`.

```json
{
  "format": "frostline.map/1",
  "app": {"name": "ParityLab"},
  "device": {"id": "iphone-17", "points": [402, 874], "scale": 3},
  "kit": "frostline 4.38.48",
  "root": "4fbd30cd1fa58e48",
  "from_map": null,
  "key": {"by": "review/preview/states.py tree_hash(norm_rows(rows)) of the node at rest", "status_bar_pt": 59, "grid_pt": 4},
  "nodes": [
    {"key": "4fbd30cd1fa58e48", "id": "4fbd30cd1fa58e48", "tree": "nodes/4fbd30cd1fa58e48.tree.json",
     "scene": "nodes/4fbd30cd1fa58e48.scene", "image": "nodes/4fbd30cd1fa58e48.png", "images": ["0337…"],
     "scene_bytes": 24933, "scene_gz_bytes": 7810, "images_bytes": 290142,
     "anchor": {"labels": ["Stack Wrap", "Tabs", "Glass Overlap (Hard)"]},
     "path": [], "scroll": {"…": "above"}, "free_text": []}
  ],
  "edges": [
    {"from": "4fbd30cd1fa58e48", "to": "e2722bfda6d0320f",
     "input": {"verb": "tap", "point": [201.0, 135.7], "target": {"id": "parity.route.tabs"}},
     "transition": "edges/4fbd30cd1fa58e48--e2722bfda6d0320f--0.scene", "ms": 474, "settled": true, "commits": 9,
     "bytes": 19813, "gz_bytes": 4708, "images": []},
    {"from": "e2722bfda6d0320f", "to": "4fbd30cd1fa58e48", "input": {"verb": "key", "key": "back"}, "…": "…"}
  ],
  "missing": [{"what": "free-text", "node": "…", "target": {"id": "parity.kb.email"}, "role": "field", "secure": false,
               "live_only": true, "c": [201, 300]}],
  "assets": {"count": 361, "bytes": 2101068},
  "crawl": {"secs": 600.4, "budget_s": 600, "nodes": 40, "edges": 210, "inputs": 0, "relaunches": 0, "backs": 0, "drags": 0,
            "nodes_kept": 0, "nodes_changed": 0, "nodes_new": 0, "edges_kept": 0, "edges_dropped": 0, "scene_sessions": 1,
            "…": "byte percentiles"}
}
```

Rules:

- **`path`:** the inputs that reach the node from a fresh launch, in order. A crawl replays them to get there, and so does a
  device woken for a miss.
- **`input`:** the review bundle's action shape. `verb` is `tap` (with `point` in points, `target`, and `scroll` when the
  list must scroll first) or `key` (`back`). A `type` input is never mapped.
- **`target`** is how a page matches a person's tap to an edge: the control under the finger, by `id`, else by `role` and
  `label` (`states.norm_text`).
- **Back:** a node's first `key back` edge is its back. The crawl presses the back key once from each node it leaves.
- **Free text is live only.** A row whose role is `field` (the kit's role for text fields, secure ones too:
  `canon/go/domain/observe/labels.go` `kindRole`; a secure field's label is `<secure field>`) is listed in `free_text` and in
  `missing` with `"live_only": true`, and is never tapped. A page answers a tap on it with its own keyboard over the drawn
  screen. Keys typed there stay on the page, and only the submit wakes a device: it replays `path`, taps the field, types the
  text and sends `return`.
- An edge whose `to` equals its `from` is a control that changes nothing the tree shows (a toggle drawn only in the scene,
  or a dead control). It is kept, because its transition is still the right thing to draw.
- A tap on a row that is not a control (role `text`) changes nothing: a page answers it from the map with no edge.

## Re-crawls (`--from-map OLD`)

A crawl given an earlier map walks it node by node along the nodes' paths. It relaunches once, opens no scene session, and
on arrival checks each node's key (one `look`, about 70 ms). A node with the same key is kept with its files and its edges,
and the edges out of it are not replayed. When an input reaches a screen with another key, the scene session opens (once),
the input runs again for its transition, and the new screen is crawled from where it was found. An old edge whose `to` is no
longer in the map is dropped. A pull request's map is then main's map with the changed part crawled again.

The key is the tree's. A change only the pictures show (a colour, an image) keeps the key, so a re-crawl keeps the old scene
files for that node. A change behind an unchanged screen (a button that now goes elsewhere) is not replayed either. A full
crawl catches both.

## What this adds to `frostline.review/1`

| Review bundle | Map |
|---|---|
| `checkpoints`, named by a flow's `takeScreenshot` | `nodes`, keyed by the same tree hash, found by the crawl |
| `cp/<id>.png`, `.jpg` (pictures) | `nodes/<key>.scene` (scene records), `assets/` (images once each), `nodes/<key>.png` |
| `actions` in one run's order, `transitions` with an MP4 `clip` | `edges`, each its own input and a `.scene` transition |
| `anchor.labels` and `dhash` | `anchor.labels`; the key is the hash |
| (none) | `path` and `scroll` per node, `free_text`, `missing`, `crawl` (budget, counts), `from_map` |

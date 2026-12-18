# review: run bundles, the browser app, live devices and take over

A product layer on top of Frostline, not part of it. Core (`canon/`, the kit) runs, acts, observes and captures; `review/` turns one run's captures into a bundle a person flips through with no device, and brokers a live take over.

- **Uses only public surfaces:** the `frostline` CLI (`test flow`, `record`, `look`, `tap`, `swipe`, `type`, `key`, `live`, `up` (and its `--state`), `down`, `status`, `device list`), its JSON output, and the bundle spec ([FORMAT.md](FORMAT.md)). It never imports `canon/` code or reads core's files. `tests/test_boundary.py` fails on either.
- **No exceptions:** the canvas server (`live/live.py`) holds one `frostline live` session per watched device: it pushes each presented frame and each call made on the device, and takes taps and swipes on its stdin. Text and keys go through `type`/`key`. Core's old H.264 viewer (removed in #1353) read frame files that core keeps private.
- **Owns:** the bundle spec, `capture.py` (one flow plus a native recording on the device's machine), `pack.py` (captures to a bundle), `canvas/` (the browser app: Devices and Change, one build that both servers serve), `live/` (the canvas server of a Frostline host: every device live and drivable on one stream, behind a token; a take-over is a grant of it), `serve.py` (tailnet server and take-over broker), `takeover_lab.py`, `statediff/` (a pull request's states against its base's, in Go: [statediff/README.md](statediff/README.md)), and the action's review step.
- **Gates:** `review/` changes run `review/tests` and lint only. They never trigger kit, canary or Darling checks.
- **Hosting:** the tailnet only (dev-box:8486; the lab's canvas forwarded to 8487). Never a public address. The canvas server refuses public and unspecified addresses and answers no /v1 call without a token.

## Take over: core's `up --state`

- Take over is core's own verb, the one an agent calls: `frostline --device rvlive up --state RUN:CHECKPOINT` (`takeover_lab.py` on the lab). `serve.py` writes the run's steps as a flow with a `takeScreenshot` named after each checkpoint (`replay_flow`), so each checkpoint is a state of that flow; the lab registers the flow with core once (`test flow --until 1`, whose answer names its `flow_run`).
- Core resumes a paused copy of the state, checks its screen against the one it was paused on, and moves it under `rvlive`; with no copy, or one that fails its check, it replays the flow up to the state on `rvlive` and checks the labels the flow asserts there. Its answer's `reached` says which (`copy` or `replay`), why a copy was not used, and how long each part took. The live view starts only after that.
- Each state of an opened run keeps `--depth` paused copies (default 2): `up --state RUN:CHECKPOINT --paused` on a name this server hands out. A state taken over in the last `--hot-minutes` keeps `--hot-depth` copies (default 4); a copy a take-over used is made again at once, by up to `--builders` prepares at once. Copies sit within `--frozen-mb` (default 12000; about 0.75 GB each), the coldest state's oldest out first.
- The CI runner and the take-over lab should be different boxes: a flow job's unnamed device runs solo and ends every device (`down --all`).

## A far browser: `review/edge`

On a long link with loss, one connection with whole pictures falls behind by seconds. The edge
is a small Go server on the machine whose address the browser opens (`edge -listen ADDR -upstream HOST:PORT|unix:PATH`; the
review server builds and runs it for `--lab`). It passes every request to the canvas server as it came, and takes over the
one stream of a page that asks for `tiles=1`:

- The page opens nine WebSockets (`GET /v1/pictures`): eight for pictures, one for input. The edge cuts a screen into tiles, sends only those that changed
  since the picture the page says it shows, and spreads them over the connections, so a lost packet holds up one of them.
  What the page does not confirm in time goes again on another connection. The first picture after the screen rested goes
  on two at once.
- **What scrolls is moved, not sent again.** A frame may say that cells show what the page already has, so many pixels away.
  Only what came into view goes as tiles. A screen that rests is sent as it is, all of it.
- The edge measures each connection and sends what fits: a coarser picture while the screen moves, a sharper one when it
  rests. It never queues an old picture behind a new one, and sharpening leaves room for the next frame and waits while a
  person acts.
- **The page never shows a mix of two screens.** It puts a frame on the screen only when every tile of it is there. Until
  then the last whole frame stays, and past one second a note says how old it is.
- Each input goes on four connections with a number; the edge gives it to the canvas server once, in order. If one input of a
  run of typing fails, the rest of that run is refused.
- If no WebSocket opens, the same tiles come over the stream itself, and the page says that pictures may lag.

**The edge's connections:** the edge holds no token of its own and opens nothing on the device. A WebSocket must come from the
page's own origin (or the review page's, `-origin`), and its first message must carry the page's id and the same token that
opened the page's stream; neither is ever in a URL. A page has at most 12 of them, a token 72, the edge 256 connections. A
stream through the edge carries pictures and calls only; a page that asks for anything else is refused. A
message is at most 8 KB in and 64 KB out; a connection silent for 30 s ends. Every input goes to the canvas server with the
page's own token and is judged there. When the canvas server ends the stream (a revoke), the edge ends every connection of
that page at once and drops what was unsent and every input not yet played.

`review/tests/link/rig.sh` runs a page over a link with delay and loss, in network namespaces of its own (no root, no change to
the machine's network). `rig.sh 270 5 node measure.mjs` is a 270 ms round trip with 5% loss in each direction.

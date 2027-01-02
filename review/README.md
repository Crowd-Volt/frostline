# review: the browser view, run bundles and pull request previews

`review/` is built on Frostline's public surfaces: the `frostline` CLI (`live`, `scene`, `look`, `tap`, `swipe`, `type`,
`key`, `device list`, `device hold`, `test flow`, `record`), its JSON output, and the bundle spec ([FORMAT.md](FORMAT.md)).
It never imports `canon/` code or reads core's files; `tests/test_boundary.py` fails on either.

- **The browser view** (`frostline view`, [docs/view.md](../docs/view.md)). The kit ships `live/` as `stack/review/live`
  and the page's build as `stack/review/canvas/dist`; `canon/go/cli/view` starts it as the account's systemd user unit.
  - `live/live.py`, the canvas server: every device of the account live and drivable on one stream, behind a token. It holds
    one `frostline live` session per watched device (each presented frame, each call made on it, and the touches sent to
    it) and one `frostline scene` session for the drawn view. Text and keys go through `type` and `key`. A grant is a token
    for one device for a while, which is what "Share access" copies.
  - `canvas/`, the page (React, built with Vite). `dist/` is committed, and `canon/ci/canvas_build_gate.py` rebuilds it
    from `src/` with the pinned node and lockfile and fails when a byte differs.
  - `live/scene/`, the drawn renderer (`frostline view --drawn`): it draws a device's layers with CanvasKit in a worker,
    under a time budget, and fills what it cannot draw yet from the device's picture. `shown.js` decides which of the two
    shows, `lead.js` moves a list under the finger before the device has answered, and `node --test
    review/live/scene/tools/*.test.mjs` runs its tests without a browser. Its code is Frostline's own, under GPL-3.0-only
    like the rest of the repository, with nothing copied in. It has one dependency, CanvasKit (Skia, BSD-3-Clause), which the
    kit builds and ships with its notices in `stack/canvaskit/NOTICES.txt`.
  - `edge/`, a small Go server for a far browser (below).
- **Run bundles** (`capture.py`, `pack.py`, `bundle_store.py`): the GitHub Action's review step captures a flow and packs
  it as a bundle a person flips through with no device ([docs/review.md](../docs/review.md)).
- **Pull request previews** ([docs/previews.md](../docs/previews.md)): `pr/` plays the old and the new build and writes the answer
  ([pr/README.md](pr/README.md)), `preview/` compares two runs by their trees ([preview/README.md](preview/README.md)), and `map/` is the
  crawler for apps without flows ([map/MAP-FORMAT.md](map/MAP-FORMAT.md)).
- **Gates:** `review/` changes run `review/tests`, the page's node tests and lint. They never trigger kit, canary or Darling
  checks, except `live/live.py`, `live/appfiles.py` and `canvas/dist/`, which the kit ships.
- **Where it listens:** loopback by default; a tailnet (100.64.0.0/10) or RFC 1918 address when asked. The canvas server
  refuses public and unspecified addresses, answers only a Host header naming its own address, and answers no /v1 call
  without a token. The page and CanvasKit are public files and need no token.

## A far browser: `review/edge`

On a long link with loss, one connection with whole pictures falls behind by seconds. The edge
is a small Go server on the machine whose address the browser opens (`edge -listen ADDR -upstream IP:PORT|unix:PATH
-token-file FILE`, built with `go build` here; it is not in the kit yet). It passes every request to the canvas server as it
came, but with the canvas server's own address as Host (`-upstream-host IP:PORT`, needed with `unix:PATH`), and takes over the one stream
of a page that asks for `tiles=1`:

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

**Where the edge listens:** loopback by default; a tailnet address (100.64.0.0/10) only with `-listen-tailnet`; never a
name, a private (RFC 1918), public or unspecified address. It answers only a Host header naming its listen address (and
`localhost:PORT` on loopback, and each `-allow-host`), with 421 for any other, before anything goes on.

**The page's proof through the edge:** before a page sends its token it asks `GET /v1/proof`, and the canvas server answers
HMAC-SHA256(token, "frostline-view proof HOST NONCE") for the Host the page asked. The edge gives the canvas server the canvas
server's own name as Host, so it vouches for the page's: `-token-file` is the account's host token, the file the canvas server
reads (`~/.config/frostline-canvas/token` by default), and on a proof request whose Host it answered the edge adds
`X-Frostline-Front: HOST` and `X-Frostline-Front-Proof: HMAC-SHA256(host token, "frostline-view front HOST UPSTREAM NONCE")`,
UPSTREAM the Host it gives the canvas server (`-upstream-host`) and NONCE that request's own. The canvas server checks the mark
with the host token and its own Host as UPSTREAM (a grant's key gets its proof the same way) and then signs HOST; a mark that
does not check gets 403 and no proof. So a process that took the edge's `-upstream` address (while the canvas server was stopped
or had moved) cannot carry the mark to the canvas server: it would have to name the canvas server's own address.

The edge also proves every connection it opens to the canvas server before it sends anything on it, for pages' requests and for
the inputs it posts itself: its first request there is its own `GET /v1/proof` for the host token, with Host UPSTREAM and a fresh
nonce, and the answer must be the host token's proof for UPSTREAM. A process on the `-upstream` address cannot give it, so the
edge closes that connection and answers the browser 502: no token, input or proof request of a page reaches that process. This
holds only while UPSTREAM is the canvas server's own name and the edge dials the address it binds. So `-upstream` takes an
address, never a name. `localhost` resolves to `[::1]` first, where live.py does not listen and any account may; a relay there
would give live.py its own name and prove. A `unix:PATH`, or an address that forwards to the canvas server (with `-upstream-host`
naming it), proves nothing by its name. It must be one only this account can open or bind, such as a socket in a 0700 folder. The edge refuses an abstract
`unix:@NAME` (no file, no mode) and the unspecified addresses `0.0.0.0` and `[::]`, and `-upstream-host` takes an address too.
The proof request carries `X-Frostline-Edge-Check: HMAC-SHA256(host token, "frostline-view check UPSTREAM NONCE")`, and the canvas server
counts a check that holds in a budget of the edge's own (512 at once, 128 a second), so pages asking for proofs never starve the
edge's connections; a check that does not hold gets 403 within the pages' budget. The edge takes the front and check fields off
every request a browser sends.

It refuses to start on a token file that is a link, another account's, open to its group or others, or larger than a token. It
reads the file once, at start: after `frostline view --new-token`, restart the edge. Until then its marks and checks are the old
token's, the canvas server refuses them, and pages through the edge fail closed (502 or a refused proof). Without `-token-file`
the edge sends no mark and checks nothing: the proof names the canvas server's address, and the page refuses it and sends its
token nowhere.

**The edge's connections:** the edge holds no token but the host token it vouches with (above), and opens nothing on the device. A WebSocket must come from the
page's own origin (or the review page's, `-origin`), and its first message must carry the page's id and the same token that
opened the page's stream, and name the same Host; neither is ever in a URL. A page has at most 12 of them, a token 72, the edge
256 connections. A connection is trusted (a flood of others does not end it) only once the canvas server marked a reply to it
as one to a good token (`X-Frostline-Authed`, which the edge takes off every reply and every request); one token holds 96
trusted connections at most, all tokens 192, and past either the longest idle one ends. A
stream through the edge carries pictures and calls only; a page that asks for anything else is refused. A
message is at most 8 KB in and 64 KB out; a connection silent for 30 s ends. Every input goes to the canvas server with the
page's own token and is judged there. When the canvas server ends the stream (a revoke), the edge ends every connection of
that page at once and drops what was unsent and every input not yet played.

`review/tests/link/rig.sh` runs a page over a link with delay and loss, in network namespaces of its own (no root, no change to
the machine's network). `rig.sh 270 5 node measure.mjs` is a 270 ms round trip with 5% loss in each direction.

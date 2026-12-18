# canvas: the Frostline page

The page a developer opens to see their iOS app on real iPhones, use it, and watch their coding agents work. One build,
served as is from `dist/` by two servers:

- **Devices** (`/`, from `review/live`): every running device as a live phone. Open one to use it: a click is a tap, a
  drag a swipe, typing types. Beside it, the session: each call the agent made, in plain words. On an agent's phone the
  first touch takes control and does only that; Give back (⌘↩) returns it. The island at the top says what needs you.
- **Change** (`/r/<id>/`, from `review/serve.py`): a pull request's screens against its base. What it adds, changes and
  leaves alone, each changed screen before and after, and a take-over into the screen on a live device.

It talks only to those servers' HTTP surface (live.py's CONTRACT v1: `src/lib/contract.ts`; serve.py's run routes). The
token comes in the link (`#t=`), is kept for the tab and taken off the address.

## Build

    npm ci
    npm run build        # type-checks, then writes dist/ (committed: the servers have no build step)

Assets are served under `/canvas/` (`vite.config.ts` base).

## Work on it with no Frostline host

`dev/replay.mjs` serves the built page and answers the same routes from a replay of real recorded runs: frames, calls and
review bundles captured from devices, never drawn. `dev/replay-build.mjs MANIFEST.json` makes that replay from captures.

    node dev/replay-build.mjs manifest.json
    node dev/replay.mjs --data DIR --listen 127.0.0.1:8497

A replayed device plays back and cannot be driven. Tailnet or loopback only, like every review server.

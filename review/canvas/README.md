# canvas: the Frostline page

The page a developer opens to see their iOS app on real iPhones, use it, and watch their coding agents work. One build,
served as is from `dist/`:

- **Devices** (`/`, from `review/live`): every running device as a live phone. Open one to use it: a click is a tap, a
  drag a swipe, typing types. Beside it, the session: each call the agent made, in plain words. On an agent's phone the
  first touch takes control and does only that; Give back (⌘↩) returns it. The island at the top says what needs you.
- **Change** (`/r/<id>/`): a pull request's screens against its base. What it adds, changes and leaves alone, each changed
  screen before and after, and a take-over into the screen on a live device. The server of these pages is not in this
  repository and not in a release yet, so `frostline view` never shows them.

It talks only to its server's HTTP surface (live.py's CONTRACT v1: `src/lib/contract.ts`). The
token comes in the link (`#t=`), is kept for the tab and taken off the address.

## Build

    npm ci
    npm run build        # type-checks, then writes dist/ (committed: the server has no build step)

Assets are served under `/canvas/` (`vite.config.ts` base).

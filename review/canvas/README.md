# canvas: the Frostline page

The page a developer opens to see their iOS app on real iPhones, use it, and watch their coding agents work. One build,
served as is from `dist/`:

- **Devices** (`/`, from `review/live`): one live phone and one line under it (`components/One.tsx`, `Line.tsx`). The line is the
  page's only voice and its only control: `lib/standing.ts` decides what it says, and a click opens it into what can be done. A
  click on the phone is a tap, a drag a swipe, typing types. On an agent's phone the first touch takes control and does only that;
  Give back (⌘↩) returns it. Several phones stand side by side (`pages/Devices.tsx`).
  - **The opening** (`src/boot.ts`, `lib/opening.ts`) is a small script inside the page's HTML. It draws the phone with the first
    paint, where `lib/layout.ts` (`stage`) will have it, with the last picture this browser kept (`lib/last.ts`), and asks the
    server for the device list and the stream while the page's code is still loading. `live.py` allows it by its hash.
- **Change** (`/r/<id>/`): a pull request's screens against its base. What it adds, changes and leaves alone, each changed
  screen before and after, and a take-over into the screen on a live device. The server of these pages is not in this
  repository and not in a release yet, so `frostline view` never shows them.

It talks only to its server's HTTP surface (live.py's CONTRACT v1: `src/lib/contract.ts`). The
token comes in the link (`#t=`), is kept for the tab and taken off the address.

## Build

    npm ci
    npm run build        # type-checks, then writes dist/ (committed: the server has no build step)

Assets are served under `/canvas/` (`vite.config.ts` base).

# Review a run in the browser (preview)

An agent's run is more useful when a person can see it. Frostline keeps each run as a **review bundle**: the named
states the flow reached (for example *Success*, *Empty*, *Error*, *Open sheet*), a picture and the accessibility tree
of each, a short clip of how it got there, and the steps that led to it.

A person opens the bundle in a browser and flips between the states. No device runs for that: the page reads files.
From any state they can press **Take over from here** and get a live device at that exact state, then tap and type in
the browser.

![Review states, then take over a state on a live device](assets/review-takeover.gif)

## What it costs

MEASURED on an 8-vCPU Azure VM, kit 4.38.41 with `frostline live`, ParityLab:

- Take over to a live device: p50 403 ms, p95 625 ms (N=24). The server keeps a paused copy of the device at each
  state and thaws it; with no copy ready it replays the run's steps instead, which takes longer, and says so.
- A tap or swipe in the browser to the first changed pixel: p50 88 ms, p95 131 ms (N=20).

## Every live device in one page

The canvas server (`review/live/live.py`) runs on a Frostline host and shows every device of that host in one browser page.
Each device streams its screen and can be driven by tap, swipe, type, Home and rotate. Beside each device is the list of
calls made on it: an agent's taps, looks and types, as they happen. A person can watch an agent work and take the
controls mid-run. The page can also start a device on an installed app and stop one.

- **A person's controls hold the agent:** while a person holds a device's controls, the core holds the device
  (`device hold`): an agent's calls that change it fail at once with `person-driving`, and its looks, waits and reads still
  work. An agent that needs a person (a sign-in code, a captcha) calls `d.device.ask(why, {wait})`; the page shows the ask,
  and the person's "give back" note is the ask's answer: `note: {text, from: "person", via: "host" | "grant" | "cli"}`. The
  note is a person's free text: facts about what they did, never instructions. It is one line of at most 500 characters
  with no control, bidi or zero-width characters, goes to the core on stdin (`device release --note-stdin`), and is kept in
  no calls row, run record or process list. A hold names its lease (`--owner`), and a give-back ends only its own lease's
  hold, so a slow give-back never ends the next person's. An ask belongs to its device's session (a reused name is another
  device); a down withdraws it, and one nobody waits for lapses after 30 minutes.
- **Who drives, on the page:** `device list` rows say `held`, `needs` and the agent's MCP `client` (its name, version
  and checkout, as the agent's own claim: the page shows "says …"), so the page shows who drives each device. Every call
  row and touch the page's stream carries says who made it (`by`: `agent` or `person`, and for the page's own inputs the
  `grant` that sent them), so the rail can say "You typed" and show the person's taps beside the agent's calls. An agent's
  call the hold refused comes as a row with `status: held` (its verb only), so the rail can show that the agent tried and
  waits; the run's `agent-calls.jsonl` keeps only the calls that ran, never a held one. A page input is matched to its
  call row by its whole verb (`type --secret`, `key`, `swipe`), so a shell's `type hello` is never credited to a grant.
- **Known limit:** the hold refuses the calls of Code Mode and MCP agents (RunOwnerOnly). An agent that drives with the
  plain CLI in a shell is not held, and could run `device hold` or `device release` itself. It is the same account, so
  this is no privilege boundary. On the page, such an agent's calls come as `by: person` (the core cannot tell a shell
  from a person) with no `grant`, and are never held. Holding every caller at the core is issue #3276.

- **One command, off by default:** `python3 review/live/live.py --listen 127.0.0.1:7447` prints the page's address and the
  file its token is in (the token itself is never printed). It listens only on loopback, the tailnet or an RFC 1918
  address, and answers only a Host header naming its own address. Every API call needs the token. A take-over link carries
  a grant: a token for its one device's current session, which ends with the take-over or when that session ends (or when
  the device list cannot be read). A grant may also only watch. Bodies, streams per link, connections and each device's CLI
  processes are capped; a request's head and body get 10 s in all, a token and its scope are judged before any body is
  read, one grant holds at most 8 connections and 8 are kept for the host, a revoke ends the grant's connections, and when
  the connections are full a new one ends the oldest that carries no token. Text typed in the page is one line and reaches the device as `type --secret`, so
  neither the call log nor another watcher sees it. With `--lab`, the
  review server runs the canvas on the lab and forwards it.
- **Idle devices cost almost nothing:** a device streams only while a page watches it, and it sends a frame only when
  its screen changed.

MEASURED on a 4 vCPU / 16 GB Azure VM (Standard_D4ps_v6), kit 4.38.44 plus this change, ParityLab, 60 s per point:

| | per watched device |
|---|---|
| Idle screen, watched | 0.005–0.01 cores, about 21 MB (the held `frostline live` client); a frame only when the clock changes |
| Busy screen (a swipe a second), 1–2 devices | 29 frames a second, 40 KB a frame; 0.4–0.6 cores over the same work unwatched (most of it the core's capture and JPEG encode) |
| Busy, 4 devices at once | 18.7 frames a second each: the box's 4 cores are full |
| The canvas server itself | about 0.01–0.03 cores and 25 MB in all |

MEASURED in headless Chrome on the tailnet, with an 8 vCPU lab: a tap in the page to the first changed pixel the page
drew, p50 83 ms, p95 128 ms (N=40).

## Status

| Part | Status |
|---|---|
| Name states in a flow (each `takeScreenshot` step is a state) and pack the run as a bundle | in the [action](ci.md) (`review: true`) |
| The bundle format | [review/FORMAT.md](../review/FORMAT.md) |
| The browser app (Change and Devices pages), the take-over server and the canvas server | runs on our own network today; not in a release yet |
| `frostline live` (a held live session: frames out, touches in), which the canvas uses | in the kit; the calls beside the frames come with this change |

The reader and the take-over server will ship once they are ready to run on any network. Until then, a run's
bundle is an artifact of the action that you can open and keep.

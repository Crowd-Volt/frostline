# Recording and testing under time scale

`frostline up NAME --time-scale N` runs the device's clocks at 1/N of the host's. One second for the app lasts N seconds
on the host, so a screen that needs 60 ms of CPU to draw still gets every 16.7 ms frame at N = 8. Use it to record clips
with no dropped frames and to drive heavy screens without racing them. It does not make anything faster.

## The one rule: durations are app time

Every duration you give a verb is in the app's seconds, at any time scale. `swipe ... 1000` is a one second swipe for
the app; at N = 16 it takes 16 s on the host. Never multiply or divide by N yourself.

| You write | Meaning |
|---|---|
| `1500`, `1.5s`, `app:1.5s` | 1.5 s of app time |
| `wall:24s` | 24 s on the host, whatever N is |

Every result echoes both (`time.durations.*.app_ms` and `wall_ms`) with `time.scale`. `frostline help time` prints this
table on the box.

## Driving: do not sleep, state what must happen

A fixed sleep is wrong twice under a time scale: too short on a slow step, N times too long everywhere else.

- Input verbs (`tap`, `swipe`, `type`, `key`) return as soon as the input is delivered; the screen settles in the
  background and the next call on the device waits for it and carries what happened as `previous_input`. With `--settle`,
  `--expect-*` or `--strict` (and always for `back`) the call waits until the screen has changed and is still again and
  says what happened in `effect` (`screen_changed`, `tree_changed`). `--strict` turns "nothing changed" into exit 18
  (`no-effect`). `--no-wait` returns as soon as the input is delivered and never watches.
- `frostline expect --visible LABEL | --gone LABEL | --pixel COND | --change | --navigated` stops a drive at the step
  that did not happen: exit 16 (`expectation`) with a screenshot and the tree. The same checks ride on an action:
  `frostline tap 64 230 --expect-visible "Factory Town" --step fly`.
- Screens without labels (a map, a game, a canvas): `--pixel X,Y=RRGGBB` (that point is that colour) or
  `--pixel X,Y,W,H=RRGGBB~T@P` (at least P % of the region is within T per channel). Display points.
  Example, "the lit venue is on screen": `frostline expect --pixel 0,160,402,540=d03020~70@2`.
- Flows: timeouts and durations are app time. `frostline test flow FILE.yaml --strict` fails an input step that leaves the
  screen unchanged at its own row; a failed row carries `screenshot` (also `failure.screenshot` in the error).
- Slow drags: `swipe --curve pan` slows to a stop (no fling). A slow or eased drag covers its first points quickly so
  iOS reads a pan and not a long press; `--no-kick` keeps the resting start.

Exit codes a drive script can branch on: 15 `not-navigated` (`back` changed the screen but did not navigate), 16
`expectation`, 17 `still` (a recording in which nothing moved), 18 `no-effect`.

## Recording

`frostline record DIR --native` writes every presented frame at the app's scale (1206x2622 on a 3x device) with its
present time on the app clock.

- The first frame is always kept. A take in which the screen never changed fails with `still` (exit 17); the take is
  kept. `--min-frames 1` accepts a still take.
- `--start-on-motion --background`, then the action, then `record --stop DIR`: the clock starts at the first new frame,
  so the clip has no dead lead-in. `record --status DIR` says what a running take is doing.
- `summary.json`: `footage_s` (app seconds of motion), `fps` (the app's own present rate), `missed` (presented frames
  the recorder did not get; 0 is the goal).
- Do not read the look --raw or take screenshots during a take: each read costs the app a frame.

## Network and timers under a time scale

MEASURED 2026-11-18 on a `--time-scale 16` device with the clock probe `canon/valtools/lab5-r7/tsprobe.c` (each line
has the host clock and the device clocks):

- Every clock the app reads runs at 1/N: MONOTONIC, REALTIME, gettimeofday, mach_absolute_time, CACurrentMediaTime and
  CFAbsoluteTime advanced 7017 ms while the host advanced 112273 ms.
- Timeouts follow the device clock: an NSURLSession request with `timeoutInterval` 4 s against a server that never
  answers failed (-1001) after 4.0 device seconds = 64 host seconds. An app's own 10 s abort timer fired at 160 host s.
- The network itself runs in host time. A fresh request that takes 130 ms on the host takes 8 ms for the app.

So a healthy network looks N times faster to the app, never slower, and no clock was found that is not scaled.

One thing does go wrong, and it is the network path, not the clocks (MEASURED 2026-11-18, lab 5 r8, `ss -tinp` on the
app's sockets every 2 s plus the request probe, scale 16 against a scale 1 control on the same box in the same hour):

- At scale 1, 160 requests in 20 minutes: median 117 ms, slowest 2.3 s, none stalled.
- At scale 16, 42 requests in 22 minutes: 7 never got a first byte and were cancelled by the app's 10 s abort timer (160
  host s), one took 300 host s. Each of them was written to a kept-alive connection that had been idle for more than
  five host minutes (319 s, 322 s, 447 s, 1035 s). The data was never acknowledged; the socket stayed ESTABLISHED and
  retransmitted. Connections idle up to 205 s answered at once.
- Without Frostline: a plain TLS connection from the same host, idle 300 s, answers; idle 340 s, no answer in 15 s (two
  CDNs). The path between this cloud VM and the internet forgets a TCP flow after about five idle minutes and says nothing.

Twenty app seconds of idleness at scale 16 are 320 host seconds. The app reuses a connection it has every reason to
believe is fresh, and the host's network has already dropped it. The stall then lasts until an app timer fires, N times
longer on the host. Nine app seconds is past a typical "slow connection" notice (8 s in the app measured).

This bites any environment whose NAT forgets idle flows: a cloud VM without a public IP (measured here), most office
and home routers on a longer fuse. The general rule: **every timeout on the host side of the network sees N times the idle
time the app thinks it has.** NAT and firewall idle timers, a server's keep-alive timeout, a token that expires by the
wall clock.

Proof of the remedy (MEASURED, same kit and box, an insert that sets TCP keepalive in host time, 45 s idle, on the app's
sockets): 39 requests in 22 minutes at scale 16, none stalled, slowest 5.1 host s; six sends on connections with no data
for 305 to 382 s were all acknowledged. Darling patch D234 (4.38 core) does this in the socket layer whenever a time scale
is set. On kits before it:

What to do today:

- Keep the take short and start it soon after the screen has loaded (run the setup right before the recorder).
- Do not judge network behaviour (timeouts, retries, offline notices) under a time scale. Test those at scale 1.
- A long drive at a high scale can see stalled requests after its first minutes. Prefer the smallest scale that
  holds the frame cost.

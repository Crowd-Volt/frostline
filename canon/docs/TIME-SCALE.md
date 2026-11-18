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

- Input verbs (`tap`, `swipe`, `type`, `key`, `hold`, `back`) return when the screen has changed and is still again, and
  say what happened in `effect` (`screen_changed`, `tree_changed`). `--strict` turns "nothing changed" into exit 18
  (`no-effect`). `--no-wait` returns as soon as the input is delivered.
- `frostline expect --visible LABEL | --gone LABEL | --pixel COND | --change | --navigated` stops a drive at the step
  that did not happen: exit 16 (`expectation`) with a screenshot and the tree. The same checks ride on an action:
  `frostline tap 64 230 --expect-visible "Factory Town" --step fly`.
- Screens without labels (a map, a game, a canvas): `--pixel X,Y=RRGGBB` (that point is that colour) or
  `--pixel X,Y,W,H=RRGGBB~T@P` (at least P % of the region is within T per channel). Display points.
  Example, "the lit venue is on screen": `frostline expect --pixel 0,160,402,540=d03020~70@2`.
- Flows: timeouts and durations are app time. `frostline flow FILE.yaml --strict` fails an input step that leaves the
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
- Do not read the ui-tree or take screenshots during a take: each read costs the app a frame.

## One command: capture

```
frostline capture /tmp/clip --app NAME --scale 3 --fps 60 \
    --setup reach.yaml --check "visible:Search" --check "pixel:0,160,402,540=d03020~70@2" --flow action.yaml
```

1. Rehearsal at time scale 1: launch, run `--setup`, hold every `--check`, record `--flow` with the native recorder.
   The frame cost (p90 of render + write) is measured here.
2. The time scale is the smallest whose frame slot (16.7 ms x N) holds that cost with 30 % to spare.
3. The take at that scale: launch, `--setup`, every `--check`, then the recorder, then `--flow`.
4. The app's own present intervals are read from the take. If more than 10 % of the intervals inside a motion are late
   for `--fps` (pauses do not count), or frames were missed, the take is made once more at the next scale and the better
   one is kept (`--retries K`; `tries` in the result has both).
5. Encode at a constant `--fps` on the app clock: `capture.mp4`. Numbers and the log: `capture.json`.

`--check` exists so a take never starts on the wrong screen. When a check does not hold, nothing is recorded: exit 16,
`<stage>-check-failed.png` beside the result, and the labels that were visible. A setup flow that fails ends the same
way with the flow report. Extra launch options go through `--up-arg` (`--up-arg=--location --up-arg=25.8,-80.2`).

**Where the time goes.** The setup flow runs again in every take, at the take's scale, so it costs N times its real
time: a 74 s setup is 5 minutes at scale 16 and 24 minutes at scale 32. MEASURED on the Factory Town capture (lab 5 r8): 36
host minutes in all, 24 of them the setup flow at scale 32, for 5 s of clip. Running the setup at scale 1 and only the
recorded flow at the picked scale would cut that to about 5 minutes, and it is not possible today: the time scale is a
property of the device, fixed when `up` creates it (the device's clocks start from one epoch at one rate, and every timer
the app has armed is on that clock). Changing the rate of a running device needs a kernel-side verb that rebases every
clock and armed timer at one instant; that verb does not exist yet. Until it does: keep `--setup` short, give
`--time-scale N --no-rehearse` when you already know the scale (saves the rehearsal and the rejected take), and remember
`capture` has no time limit of its own (`--timeout S` sets one).

Put flows and the output directory where the Frostline service can read and write them (`/tmp`, `/var/tmp`).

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

- Keep the take short and start it soon after the screen has loaded; `capture` does this (the setup runs right before
  the recorder).
- Do not judge network behaviour (timeouts, retries, offline notices) under a time scale. Test those at scale 1.
- A long drive at a high scale can see stalled requests after its first minutes. Prefer the smallest scale that
  holds the frame cost; `capture --time-scale auto` picks it.

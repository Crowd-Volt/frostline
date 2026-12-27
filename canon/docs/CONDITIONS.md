# Conditions: a slower network, a slower phone

`frostline device conditions` runs one device under a slower or broken network, a slower CPU, or both, as the throttling menu in
Chrome DevTools does for a page. It works on a running device, changes nothing for any other device or for the machine, and ends
with the device.

```sh
frostline device conditions "Crowded venue"          # by name; case, spaces and dashes do not matter
frostline device conditions "Slow 4G" --slower 4     # a preset with a change
frostline device conditions --delay 300 --down 500 --save "Basement bar"   # your own
frostline device conditions "Slow 4G" --port 8443    # an API at api.example.com:8443
frostline device conditions                          # what is in force
frostline device conditions list                     # every preset
frostline device conditions off
```

Code Mode: `d.device.conditions("Slow 4G", {slower: 4})`. CI: put the conditions on, then `frostline relaunch`, then test, so
the app's first connection is under them too.

## The presets

| Name | Round trip | Down | Up | Loss | Drops out | CPU |
|---|---|---|---|---|---|---|
| Fast 4G | 60 ms | 8.1 Mbps | 1.35 Mbps | | | |
| Slow 4G | 150 ms | 1.44 Mbps | 675 kbps | | | |
| 3G (also "Slow 3G") | 400 ms | 400 kbps | 400 kbps | | | |
| Offline | no network | | | | | |
| Crowded venue | 600 ± 300 ms | 256 kbps | 96 kbps | 3 % | about 5 s about every 30 s | |
| Old phone | | | | | | 4x slower than normal here |

The table is `canon/go/domain/conditions/presets.json`. Your own presets are in `presets.json` in the state folder's `conditions`
folder, in the same form; `--save NAME` writes one and `--remove NAME` takes it away.

**What an app gets is slower than these numbers.** They describe the line. The time the real server takes is added to every request, and
a whole transfer is slower than the line's rate, because its first bytes wait for the round trips. MEASURED 2026-12-22 against a server
50 ms away: under Slow 4G a request took 217 ms and a download ran at 1.26 Mbps, and under Fast 4G 118 ms and 5.5 Mbps. The larger the
file, the closer to the line's rate.

**Fast 4G, Slow 4G and 3G are Chrome's published numbers** (`NetworkManager.ts` in ChromeDevTools/devtools-frontend). Chrome publishes
two delays for each: the round trip it aims at (60, 150 and 400 ms) and a larger one it adds once to every request (165, 562.5 and
2000 ms), because it does not slow a connection's set-up. Frostline slows the connection itself, so it uses the round trip, and a
new connection pays it several times, as on a phone.

**Crowded venue is our estimate**, not a measurement of a venue.

**Old phone names no phone.** It means that an app gets a quarter of the work done that it gets on this machine when the machine is
quiet. That holds for work on one thread, which is what an app's own code mostly is. The cap is 30 % of one CPU for
the whole device, so work spread over several CPUs slows more: four busy threads would slow about 13 times. An app that is still
starting shares the cap with its own start-up: let it settle before you measure. Nobody has compared any of it with a real iPhone. A preset that slows the CPU and names an iPhone is refused.

## What it reaches, and what it does not

- **HTTP and HTTPS by name**, from any library that looks names up through iOS, web views included.
- **Ports 80 and 443, and the ones you name:** `--port 8443` (repeatable, at most 4; `--save` keeps them). `--port 8443` alone adds it to
  the conditions in force. Nothing else opens a port, whatever the app does. When the 4 give way to others, the process that carries
  them starts anew, and every connection the app has open through it ends.
- **A name at any other port is refused, and `--port` carries it.** For a React Native app the answer and `status` list the server in
  `refused` with its host and port, within a second or two, and `next` is the command. For any other app nothing can name it: a request
  that fails only under conditions, to a server at an unusual port, needs `--port`.
- **At most 4 devices of one account under a network preset at a time**, fewer when you name ports: each preset holds 2 of the account's 8
  forwards, and one more for each `--port`. The next device is refused with that reason and runs on as normal. Start them one after
  another: of 8 started in the same moment only 2 got one. A slower CPU alone needs no forward.
- **A port that a `net forward` of the device uses** leads to that forward, whatever the name.
- **Not: connections opened before**, connections to an IP address, connections to localhost (a server on this machine, a
  `net forward`), and UDP. They run at full speed, and the answer lists the open ones in `outside`. (Offline goes further, see below.)
  `frostline relaunch` ends the ones the app had open before.
- **A connection that is neither HTTP nor TLS with a name**, such as MQTT, goes to the host the app looked up when it has looked up
  only one. When there were several, it is refused and listed in `refused`: its bytes could belong to another host.
  A protocol in which the server speaks first gets no answer.
- **A host the device did not look up is refused**, and so is an address or `localhost` in a request's `Host` line.
- **Only the lookups of where a name leads** are ours. Others (SRV, TXT, MX) go to the device's own DNS.
- **After `off`** nothing more is taken or opened. A connection that is still open goes on at full speed, and the ports stay leased
  until the last one ends.
- **A new device starts as normal**: a fork, and a relaunch that starts a new device to switch WebGL on or off.
- All names share one address, so an app may put two hosts on one HTTP/2 connection where it would normally use two.
- **Loss** is a wait: a lost packet holds what is behind it back for one more round trip (at least 200 ms), as TCP does. The app
  never sees a packet missing.
- **Offline** tells iOS too: `NWPathMonitor`, NetInfo's `isConnected` and `SCNetworkReachability` say that there is no network, and
  hear when it is back. New connections of `URLSession` and Network.framework to anything but the device itself end at once with the
  error of a phone without a network, also to an IP address. A program's own BSD socket to an IP address still goes through, and the
  interface list (`getifaddrs`) keeps the Wi-Fi's address.
- A slower CPU slows everything in the device: the app, iOS's own processes and drawing, which a phone does on its GPU.
- `--seed N` repeats the same drop-out times. Which packets are lost does not repeat: it depends on how the app's bytes fall into
  packets, and one more lookup changes it.

## Situations

| Situation | State | How |
|---|---|---|
| To the background and back | works | `frostline device home --for 3`, `frostline device foreground` |
| Memory warning | not yet | iOS reads it from a file that `SIMULATOR_MEMORY_WARNINGS` names, and Frostline does not set that when it starts an app |
| Low Power Mode | not yet | the device keeps the setting when it is posted, but no app has been seen to react |
| A hot phone | not yet | the state did not stay when it was posted |

## Recordings

`summary.json` of every recording has `conditions`: what the device ran under when the take began, then each change until it
ended. `null` is a device that ran as normal.

## How it works

One keeper process for each device under conditions, in a systemd user unit (`frostline-conditions-ID.service`) bound to the
device's launch unit.

- **Network.** The keeper sits on the device's own DNS socket, as a forward with a name does, and answers host names with the device's
  forward address. There it holds a forward lease for each port it carries, at most six, reads the host from the TLS or HTTP request, and
  relays through one modelled line. The leases count toward the account's eight and go back when the keeper ends, so a preset without a
  network that follows one with a network still holds them.
- **Ports.** Only your request takes a lease. Once a second the keeper reads what is new in the log the runtime keeps of a React Native
  app's requests, for what the app could not connect to.
- **What the relay lets through.** Connections from the device's own cgroup only, to hosts the device looked up, never to a metadata
  address, and for a device with a `localhost` of its own (`up --own-localhost`) to nothing of this machine. It dials from outside the device, so what keeps devices out on this machine (`agent-device`, the device hub, `frostline serve`,
  the core's socket, the Metro front) refuses a `frostline-conditions-*` unit as it refuses a device (`devicecg.ActsForDevice`).
- **CPU.** `CPUQuota` on the device's unit: 100/N percent of one CPU, and 5 for the device's upkeep, in periods of 20 ms with one
  period's burst.
- **When the keeper ends**, however it ends, systemd runs `frostline_conditions.py release`: the cap goes and the device's DNS daemon
  gets its socket back.

It needs no right Frostline did not have: the leases are the ones `net forward` takes, the unit and its quota are the account's own.

## Why a cap, and not a slower clock

The other way tried: slow the device's clock to a quarter, so the machine has time to spare, then cap. Both were as steady on a busy
machine once the cap had its burst (the pull request has the table). The slower clock took four times as long for the same test, and a
person cannot use a phone at a quarter of its speed.

## What a root service could add

Not built, because each needs a right no member has today: sending all of a device's traffic to the relay by its cgroup, whatever the
port, address or protocol (one rule beside the ones a forward lease has), and ending the connections a device already has open.

# Frostline quickstart (0.1 preview)

Frostline runs arm64 iOS **simulator** builds on an arm64 Linux box. You, or your agent, drive them with one command:
`frostline`. It is the same program on the box and on your laptop. On the box it talks to the box's service directly; on a
laptop it talks to it over HTTPS. Output is one JSON object when piped or with `--json`, and short text in a terminal.

Contents: [5 minutes from a laptop](#5-minutes-from-a-laptop) · [Agent setup](#agent-setup) ·
[From a shell](#from-a-shell-the-first-hour) · [Run the box](#run-the-box) · [Limits](#limits)

## 5 minutes from a laptop

You need:

- A box that is installed ([INSTALL.md](https://github.com/crowd-volt/frostline/blob/main/INSTALL.md)): your own, or a
  team box with a Unix account for you.
- A macOS or Linux laptop (x86_64 or arm64) with `curl`.
- A network route from the laptop to the box: a tailnet, a VPN or private network, or an ssh tunnel. A public internet
  route is not supported.

**1. Invite.** On your own box, run this from your own shell on the box (no `sudo`):

```sh
frostline serve invite                    # no tailnet: add --host 127.0.0.1 and use an ssh tunnel
```

It switches on your serve (it stays on, also after a reboot or upgrade). A login ends with
`frostline token revoke NAME` (`frostline token ls` names them). Switching the serve off does not end logins; to do that:
`systemctl --user disable --now frostline-serve.service frostline-forward-broker.socket frostline-mcp-broker.socket`.
On a team box an admin runs this instead:

```sh
sudo frostline team add NAME
```

It prints one install line, `curl -q -fsS --pinnedpubkey sha256//PIN -k https://HOST:PORT/i/XXXX-XXXX | sh`. The
8-character code at its end is the invite: one use, valid 24 hours, shown once. Do not remove the pin; without it anyone on the network path can run code on your laptop.

**2. Install.** Paste that line on your laptop, as yourself (not root). Copy it whole; never drop the
`--pinnedpubkey` part. It
installs `~/.local/bin/frostline`, checks the download against the box's key and logs you in, so there is no separate
login step. The login lasts 90 days; then ask for a new invite.

**3. Give your agents the tools.**

```sh
frostline mcp install --device NAME
```

It adds the `frostline` MCP server to Claude Code (with the agent skill), Codex and Cursor, whichever are on the laptop.
It prints one line per file, and `--diff` shows the changed lines. `--dry-run` writes nothing, and
`--client claude|codex|cursor` picks one. Restart the agent.

**4. First look and tap.** Build your app for the arm64 iOS simulator (`-sdk iphonesimulator -arch arm64`) with an iOS Deployment
Target no newer than the runtime (26.5); `app add` refuses a newer one. A device build
(`.ipa` or `.xcarchive`, development, ad hoc or enterprise) runs too; App Store downloads are encrypted and do not. Adding a build of an app you already added (the same bundle id) under another
`--name` replaces the older copies and keeps the 2 newest for rollback (`--keep N` or `--keep all` keeps more). A copy
launched in the last 14 days stays. A React Native or Expo dev build is never a copy of a release build with its JS baked
in, or the reverse; a native app's Debug and Release builds are copies of each other, so add those with `--keep all`. For
JS-only changes of a React Native or Expo app, use one dev build and `frostline rn up` instead of a new add per change.
Your apps that no `frostline up` started for 14 days are marked unused in `frostline app list` and `frostline doctor`; an
`app add` removes them a week after you were first shown so (JSON answers do not count), and says which. An `up` keeps an
app, and so does `frostline test flow FLOW.yaml --app NAME`; `--keep all` removes none. After an update from a kit that
kept no launches (alpha-4.38.33.1 and older), the 14 days count from the update.

```sh
frostline app add MyApp.app                  # .app, .ipa, .xcarchive, .zip or .tar.gz; uploaded from the laptop
frostline up MyApp                       # returns at the first screen
frostline look                           # labels, roles, frames and a verdict (--image adds the picture to the JSON)
frostline look --out home.png            # a PNG on the laptop
frostline tap "Sign in" --wait 5 --expect-visible "Welcome"   # use labels that your app shows
frostline down
```

No build at hand? Use `frostline up settings`, then `frostline tap "General" --expect-visible "About"`.

Or ask your agent: "With frostline, launch settings, open General and show me the screen."

## Agent setup

The MCP server has two tools. There is no tool per command.

- `execute` runs a JavaScript or TypeScript script against a device. `d.*` calls are synchronous.
- `search` finds operations and their TypeScript types. The resource `frostline://run/fl.d.ts` lists them all.

A server started by `mcp install` (a laptop login) adds two tools that run on the laptop: `rn` (React Native with your
local Metro) and `net` (a backend on your laptop).

```js
d.up({app: "settings"});
d.tap("General", {expect: {visible: "About"}});
console.log(d.look().labels.map((l) => l.label));
```

A call that fails throws a `FrostlineError` with a `code` and a `message`. The script can catch what it can act on, such
as `not-found`, `expectation` or `scope`.

- **Which device.** With `--device NAME` every call that names no device goes there, so you and the agent can look at the
  same screen. Without it, each connection gets its own device, which goes down 120 s after the agent disconnects.
- **The skill.** `mcp install` gives it to Claude Code. For another agent: `frostline mcp skill --install --dir DIR`, or
  `frostline mcp skill --print`. The server also serves its own build's skill (resource `skill://frostline/SKILL.md`,
  prompt `frostline`) and names its version in its instructions. `frostline update` on a laptop, and each `frostline mcp`
  start, bring the copies in your agents' `skills/frostline` folders (Claude Code's, Codex's, `~/.claude-NAME`, `~/.agents`,
  `~/.cursor`) to the installed build's text. They rewrite only a copy that is exactly a text frostline wrote: they add none
  and keep a copy you edited. `frostline mcp skill --refresh` does it by hand, and
  `FROSTLINE_SKILL_REFRESH=0` turns it off.
- **No laptop login?** Run the server over ssh: `claude mcp add frostline -- ssh you@BOX frostline mcp`. `execute` and
  `search` work; file paths are then on the box.
- **An agent on the box itself:** `claude mcp add frostline -- frostline mcp`. `frostline mcp install` is for a laptop
  login and refuses on the box.
- **One device only.** On the box, as yourself, make a token that is pinned to one device (it prints once; save it in a
  file on the laptop): `frostline token create --name N --scope drive --device D`. Log in with it **under its own
  name**, or it replaces your login:

  ```sh
  frostline login URL --pin PIN --core-key FP --name BOX-agent --token-file FILE
  frostline context ls --json              # URL, PIN and FP are the url, pin and core fields here
  ```

  `FP` is the `core` field of `frostline context ls --json`.
- **Turn scripts off.** `execute` (Code Mode) is on by default. A box admin turns it off with `--no-code-mode` at
  install, or `echo off | sudo tee /etc/frostline/run`.
- **Secrets.** Agents log tool arguments. Do not put a password or token in a script.

### React Native, and backends on your laptop

Start Metro and your backends yourself; Frostline starts neither. Run these where they run:

```sh
frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home
frostline rn down
frostline net forward 8081               # any other service on this machine: carry it to the device
frostline net status                     # the forwards and the address
frostline net forward 8081 --end         # end it
```

The app reaches a forward at the address that `frostline net status` prints. Read it before you start Metro.

## From a shell: the first hour

These commands run on a laptop and on the box:

```sh
frostline app add MyApp.app                  # once per build
frostline up MyApp --minutes 60          # a session lasts 23 minutes unless you say otherwise (1 to 1440)
frostline look
frostline tap "Sign in" --wait 5 --expect-visible "Welcome" --step sign-in
frostline type "hello"                   # into the focused field; passwords: type --secret < FILE
frostline swipe 200 700 200 200 300      # points from the top-left; the last number is ms
frostline wait "Loading" --gone --timeout 20
frostline expect --visible "Welcome" --step signed-in     # exit 16 with a screenshot and the tree if not
frostline look --raw                        # every label with its position
frostline logs --native --tail 40        # the app's stderr
frostline record /tmp/take --seconds 5 --video --min-frames 1     # frames, times and a video (also of a still screen)
frostline device list                             # your devices
frostline down --all --wait              # stop them all and check that nothing is left
```

A laptop's `frostline help` lists what runs there, and `frostline help VERB` shows its options. Commands such as
`status`, `doctor`, `autopsy`, `report` and `frame stats` also run from a laptop. Box-only commands (`run`, `gc`,
`artifacts`, `setup`, `serve`, `team`, `token`, `device trust|untrust` and help topics other
than `team`) print the `ssh` form on refusal. On the box:

```sh
frostline doctor                         # check the machine, kit and tools
frostline status                         # state, time left, the background job
frostline frame stats --seconds 5        # frame rate, memory and CPU for one window
frostline run check.ts                   # the same scripts that MCP execute runs
frostline run show                       # what the last run was and how it ended
frostline help --json                    # every command, option and exit code
```

Three rules:

- **Wait on a condition, never on a clock:** `wait LABEL` (or `--gone`), `tap LABEL --wait 10`, `wait --still`.
  On the box also `frostline wait --for ready|device-gone|cache-ready`.
- **Check each step:** add `--expect-visible` (on `tap` also `--expect-gone` or `--expect-change`) to the action,
  or run `expect` after it.
- **Read the reply:** `ok`, then `error`, `message` and `next` (the command to run next).

**Inputs wait for the screen.** `tap`, `type`, `swipe` and `key` return once the screen is still. With `--no-settle`
(scripts: `settle: false`) they return once the input is delivered (`settled: false`); the next call on that device waits
until the screen is still, and its reply can carry the result as `previous_input`. Add an `--expect-*` check to learn in
the call whether the input did anything.

**Durations are app time.** On a device started with `up --time-scale N` the app's clock runs N times slower, so
animations render every frame. On the box, `frostline help time` has the rules.

**Freeze and step.** Any running device can be frozen without a restart: `frostline frame freeze`, `frostline frame
step 10 --out /tmp/frames` (every frame as a PNG), `frostline frame resume`; scripts use `d.frame`. To watch what an
input does frame by frame: `frame freeze`, `tap 200 400`, `frame step 3`, `look --out f.png`, step again; the input is
delivered as you step, and the frozen device takes the next one after it has been stepped through. To capture an
animation as it runs, `record` and `d.record` need no freezing. From another machine, with a token, `frame freeze`,
`step`, `resume` and `status` need the admin scope, in the CLI and in `d.frame` alike; `frame stats` needs drive.

**Clean state.** `frostline up MyApp --clear-state` (or `relaunch --clear-state`) erases the app's saved data and
keychain items first (add `--keep-keychain` to keep the keychain). Saved data otherwise survives `down` and `up`.

**Devices.** On a team box your plain `up` uses your own device. `--device NAME`, or `export FROSTLINE_DEVICE=NAME`,
picks another of yours. If two or more of yours are up, name one.

### Tests (on the box; needs a Mac once)

XCTest needs Xcode's XCTest files, which are not in the kit. They come from your Mac's Xcode (26.6 or later), once
per machine; you need only the simulator platform's test files, not Xcode.app. `frostline test xctest PATH --list` works
without them.

```sh
# on the Mac (the Xcode that `xcode-select -p` names):
COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata --no-fflags -C "$(xcode-select -p)/Platforms/iPhoneSimulator.platform" \
  -czf xctest-files.tgz Developer/Library Developer/usr
scp xctest-files.tgz you@BOX:/var/tmp/
# on the box:
mkdir -p /var/tmp/xct && tar -C /var/tmp/xct -xzf /var/tmp/xctest-files.tgz
sudo bash /opt/frostline/install/install.sh --yes --xctest-platform /var/tmp/xct/Developer    # once per machine
frostline test xctest path/to/test-products --list
frostline test xctest path/to/test-products --junit out.xml
```

Maestro-style YAML flows run with `frostline test flow app.yaml --app MyApp` (a subset of Maestro; add `--dry-run` to
only check the file). `frostline help loop` shows a flow file. A flow that starts with `launchApp` needs `--app` when no device is up:
the file's `appId` does not pick the app. The device stays up after the flow, so run `frostline down` before a flow of
another app.

### When something goes wrong

From anywhere: `frostline device list`, `frostline look --raw`, `frostline look --out s.png`, `frostline logs --native --tail 40`,
`frostline autopsy`, `frostline doctor`, `frostline report --out /tmp`.
On the box:

```sh
frostline autopsy                        # why the last launch failed
frostline logs --run last --native       # logs of a run that has ended
frostline report --out /tmp              # one scrubbed .tar.gz bug bundle; it never uploads anything
frostline gc --dry-run                   # disk: what can be removed (gc --yes removes it)
```

Review the bundle before you send it: screenshots can show secrets.

## Run the box

First install: [INSTALL.md](https://github.com/crowd-volt/frostline/blob/main/INSTALL.md). A one-person box needs
nothing more for your laptop: `frostline serve invite`. For several people, install with `--team`. A box installed without
it can run the installer again with `--team`; apps and saved data are kept.

```sh
sudo bash ./install-RELEASE.sh --yes --team
```

| Task | On the box |
|---|---|
| Add a person (the account must exist: `sudo adduser NAME`) | `sudo frostline team add NAME` |
| New invite, or the old login expired | `sudo frostline team invite NAME` |
| Withdraw an unused invite | `sudo frostline team invite --revoke ID NAME` |
| List people or devices, remove a person | `sudo frostline team ls`, `sudo frostline team ls --devices`, `sudo frostline team remove NAME` |
| Make somebody an admin, or set a device cap | `sudo frostline team set NAME --admin`, `sudo frostline team set NAME --slots 6` |
| Set the box-wide device cap | `sudo frostline team box --slots 24` |

**Team members are trusted.** Each member runs their own core, state (`~/.local/state/frostline`), apps, devices and
serve under their own Unix account. The OS separates members like shell accounts on a shared host: it does not defend
against a member with root or a kernel exploit, and members share CPU, memory, disk and network. Add only people you
would give shell access on the box.
Details: [SECURITY.md](https://github.com/crowd-volt/frostline/blob/main/SECURITY.md).

Each member has their own user unit `frostline-serve.service` (a port from 7401 up). `team add` and `team invite`
switch it on; upgrades restart the ones that are on. To switch one off: as the member,
`systemctl --user disable --now frostline-serve.service` (or as root,
`sudo systemctl --machine=NAME@.host --user disable --now frostline-serve.service`).

### How a laptop reaches the box

The invite pins the serve's key, so a proxy that ends TLS in the middle cannot work. The route must carry the TCP
connection to the serve.

- **Tailnet.** Nothing to set up: the invite names the box's tailnet address.
- **VPN or private network.** Name one address of the box, restart each member's serve and make a new invite. Open TCP
  7401-7499 to your laptops only.

  ```sh
  echo 192.168.1.20 | sudo tee /etc/frostline/serve-listen    # root-owned; loopback, private, link-local or tailnet only
  sudo systemctl --machine=NAME@.host --user restart frostline-serve.service
  sudo frostline team invite NAME
  ```

  If a member's serve does not come back, fix or remove the file, then:
  `sudo systemctl --machine=NAME@.host --user reset-failed frostline-serve.service && sudo systemctl --machine=NAME@.host --user restart frostline-serve.service`.
- **ssh tunnel.** With no tailnet and no `serve-listen`, a serve listens on loopback.

  ```sh
  sudo frostline team invite NAME --host 127.0.0.1    # on the box
  ssh -N -L 7401:127.0.0.1:7401 you@BOX               # on the laptop; use NAME's port; keep it running
  ```

  Then run the install line. For another local port, change the port in the line's URL; the box writes the address
  you used into the installer. Keep the pin.
- **Public internet: not supported in 0.1.** Do not give a serve a public address, forward a public port to it or
  publish it through a public tunnel.

### Updates

`frostline update` on a laptop replaces the laptop's program with the build its box serves. On the box, see
`ALPHA-UPDATE.md` (`frostline update --from KIT.tar --sha256 HEX`, `frostline update --rollback`).

## Limits

- Apps run in software on Linux. Some frameworks draw wrong or not at all; there is no camera.
- WebGL in web views (three.js, 3D product viewers) starts off. When an app asks for it, `look` says so: run
  `frostline relaunch`, which restarts the device with WebGL on (with a live `net forward` or a recording it says to run
  `down` and `up` yourself), and the app starts with it from then on. `up APP --variant webgl` turns it on from the
  first launch, `--variant nowebgl` turns it off; either is saved for the app, and `frostline status` and
  `frostline app list` show it.
- Speed, density and compatibility figures for 0.1:

  Frostline is measured against Apple's iOS 26.5 Simulator on a Mac: the same apps and the same scripted taps, compared by screenshot and accessibility tree. On alpha-4.38.32 (2026-12-07), 75.0% and 76.3% of comparable steps across 77 apps match the Mac in two full runs (steps spoiled by live content or capture timing are not counted; an all-black capture is never counted as a match; the blank-capture fix is applied to the recorded scores). Counting every compared step, 70.2% (416 of 593) match in both runs; three one-off infrastructure failures (CodeApp, SwiftRadio, AppFlowy) cost that figure about 3 points. In a separate ladder of 104 apps, 100 launch and stay up, 97 respond to input, and the first screen matches the Mac for 47 of the 74 apps with a reference capture. The biggest sources of difference are live server data and other faults on the Mac reference side, screens captured before an app finishes drawing, layout at some screen scales, some graphics engines, and maps.

  Density, on an 8-vCPU, 31 GiB ARM64 Linux host (`Standard_D8ps_v6`, Ubuntu 24.04, kernel 7.0, software rendering, shared dyld cache ready). Idle figures are from alpha-4.38.18, two runs per point: a light UIKit app (Bark) uses 906 MiB PSS for one device, and 348 and 307 MiB PSS per device at 8 and 16 idle devices (about 400 MiB per device of actual box RAM, counting tmpfs and kernel page tables; 7.5 GiB of box RAM in use at 16 devices). Each idle device takes 0.011–0.026 cores and 200–350 kernel wakeups a second (3.8% of total host CPU at 16 idle devices, `frostline-core` included). Launching Bark takes 6.4 s alone (warm or `--clear-state`), about 6.8 s beside 3 or 7 idle devices under `--cpus auto` (a launch uses every CPU until it is ready; 8.0–8.8 s on 4.38.18, which does not have that yet), and 13–16 s until all are ready for 8 launches at once. By default Frostline allows one device per vCPU, up to what memory holds at 1.5 GiB each after 2 GiB: 8 on this host (alpha-4.38.21 and earlier allow 5; `FROSTLINE_MAX_DEVICES` changes it), and one non-root account holds at most max(8, 2 × devices up) calls at once, never more than 24. Under continuous back-to-back UI driving (`tap`, `look`, `swipe`), measured by an independent verification on a 4.38.12-based build, 8 vCPUs saturate at about 8 active light devices (peak 6.1 operations a second, `tap` p95 2.0 s; up to 32 idle devices fit in RAM), while a heavier Flutter app (LocalSend, about 850–890 MiB of box RAM per device; its home screen animates all the time, so it takes about 1 idle core alone and 0.15–0.17 per device at 16) saturates the host at 4–8 active devices (14.8 GiB of RAM and 32–36% CPU with 16 idle). Devices share the host CPUs by default (`--cpus share`): measured on alpha-4.38.31 (8 vCPUs, Wikipedia driven back to back, two runs per setting), `look` answers in about half the time of `--cpus auto`'s fixed per-device blocks at 12 and 16 active devices (p50 150 against 240–280 ms at 12, 200–220 against 405–450 ms at 16) on about 10% less box CPU, at the same throughput (7.6 against 7.1–7.4 operations a second at 12, 8.0–8.1 against 7.9–8.0 at 16); tap-to-look p95 at 16 active is 0.7 s longer (6.1 against 5.4 s). `--cpus auto` keeps the fixed blocks. A `--cpus N` device's CPUs stay its own: a default device started beside it leaves them out, and one already running moves off them. A default device sizes its thread pools once, at `up`, for the devices live then (or `--slots`), so results depend on start order: the first devices on a box keep larger pools than later ones. A moved device keeps its pool size and its narrowed CPUs until it goes down, even after the `--cpus N` device has gone (a `relaunch` more than 10 minutes after the move starts on the launch-time CPUs, as with `--cpus auto`).

- A laptop login covers driving devices, adding apps, forwarding and MCP. Some commands are box-only for now.
- The macOS and Linux laptop programs ship in the kit; the install line has not been run end to end on a Mac yet.

Read [ALPHA-KNOWN-ISSUES.md](ALPHA-KNOWN-ISSUES.md) before you rely on Frostline.

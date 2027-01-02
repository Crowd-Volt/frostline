# Frostline quickstart (0.6.2)

Frostline runs arm64 iOS **simulator** builds on an arm64 Linux box. You, or your agent, drive them with one command:
`frostline`. It is the same program on the box and on your laptop. On the box it talks to the box's service directly; on a
laptop it talks to it over HTTPS. Output is one JSON object when piped or with `--json`, and short text in a terminal.

Contents: [5 minutes from a laptop](#5-minutes-from-a-laptop) · [Agent setup](#agent-setup) ·
[From a shell](#from-a-shell-the-first-hour) · [Run the box](#run-the-box) · [Limits](#limits)

## 5 minutes from a laptop

**1 to 3. Connect the laptop.** The [laptop page](../../docs/laptop.md) has each step, the routes to the box, logins and
updates. In short:

```sh
ssh you@BOX frostline connect you@BOX | sh   # on the laptop, for your own box: installs the client and connects it over ssh
# a team box: an admin runs sudo frostline team add NAME; paste the install line it prints on the laptop, whole
frostline mcp install --device NAME       # on the laptop: the tools for your agents; then restart them
```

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

No build at hand? The built-in apps are `settings` and `safari`: use `frostline up settings`, then `frostline tap "General" --expect-visible "About"`.

Or ask your agent: "With frostline, launch settings, open General and show me the screen."

## Agent setup

The MCP server has two tools. There is no tool per command.

- `execute` runs a JavaScript or TypeScript script against a device. `d.*` calls are synchronous.
- `search` finds operations and their TypeScript types. The resource `frostline://run/fl.d.ts` lists them all.

On a laptop login the server adds three tools that run on the laptop: `app` (upload a build), `rn` (React Native with your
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
- **The skill.** `mcp install` gives it to Claude Code and Codex. For another agent: `frostline mcp skill --install --dir DIR`, or
  `frostline mcp skill --print`. The server also serves its own build's skill (resource `skill://frostline/SKILL.md`,
  prompt `frostline`) and names its version in its instructions. `frostline update` on a laptop, and each `frostline mcp`
  start, bring the copies in your agents' `skills/frostline` folders (Claude Code's, Codex's, `~/.claude-NAME`, `~/.agents`,
  `~/.cursor`) to the installed build's text. They rewrite only a copy that is exactly a text frostline wrote: they add none
  and keep a copy you edited. `frostline mcp skill --refresh` does it by hand, and
  `FROSTLINE_SKILL_REFRESH=0` turns it off.
- **No laptop login?** Run the server over ssh: `claude mcp add frostline -- ssh you@BOX frostline mcp`. `execute` and
  `search` work; file paths are then on the box.
- **An agent on the box itself:** `frostline mcp install` there adds `frostline mcp` to the box's own Claude Code,
  Codex and Cursor (or by hand: `claude mcp add frostline -- frostline mcp`).
- **One device only.** Make a token pinned to one device: [Your login](../../docs/laptop.md#your-login).
- **Turn scripts off.** `execute` (Code Mode) is on by default. A box admin turns it off with `--no-code-mode` at
  install, or `echo off | sudo tee /etc/frostline/run`.
- **Secrets.** Agents log tool arguments. Do not put a password or token in a script.

### React Native, and backends on your laptop

React Native and Expo with your own Metro: [docs/react-native.md](../../docs/react-native.md). Any other service on your laptop:

```sh
frostline net forward 8081               # carry this machine's port 8081 to the device
frostline net status                     # the forwards, and the address the app uses for them
frostline net forward 8081 --end         # end it
```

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
frostline record /tmp/take --seconds 5 --video --min-frames 1     # frames, times and video.mp4 (also of a still screen)
frostline device list                             # your devices
frostline down --wait                    # stop it and check that nothing is left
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
- **Read the reply:** `ok`, then `error`, `message`, `next` (the command to run next), `or` (other commands) and `hint` (words).

**The next call waits for the screen.** An action returns when it took effect; the next look or action waits for the
screen to settle; `--settle` to wait inside the call (scripts: `settle: true`). The reply says `settled: false` and
`first_effect_ms`, and the next call's reply can carry the result as `previous_input`. Add an `--expect-*` check to learn
in the call whether the input did anything.

**Durations are app time.** On a device started with `up --time-scale N` (deprecated) the app's clock runs N times
slower. To see every frame of an animation, step it, as below. On the box, `frostline help time` has the rules.

**Freeze and step.** Any running device can be frozen without a restart: `frostline frame freeze`, `frostline frame
step 10 --out /tmp/frames` (every frame as a PNG; `--scale native` for the app's own resolution), `frostline frame resume`; scripts use `d.frame`. To watch what an
input does frame by frame: `frame freeze`, `tap 200 400`, `frame step 3`, `look --out f.png`, step again; the input is
delivered as you step, and the frozen device takes the next one after it has been stepped through. To capture an
animation as it runs, `record` and `d.record` need no freezing. From another machine, with a token, `frame freeze`,
`step`, `resume` and `status` need the admin scope, in the CLI and in `d.frame` alike; `frame stats` needs drive.

**Clean state.** `frostline up MyApp --clear-state` (or `relaunch --clear-state`) erases the app's saved data and
keychain items first (add `--keep-keychain` to keep the keychain). Saved data otherwise survives `down` and `up`.
`relaunch --clear-state` keeps the running device's system caches of the same app (map tiles, the trust database); use
`up --clear-state` for a cold device.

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
xct=$(mktemp -d) && tar -C "$xct" -xzf /var/tmp/xctest-files.tgz   # a new folder only you can write
sudo bash /opt/frostline/install/install.sh --yes --xctest-platform "$xct/Developer"    # once per machine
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

First install: [docs/install.md](../../docs/install.md). A one-person box needs nothing more for your laptop:
`ssh you@BOX frostline connect you@BOX | sh`, run on the laptop.

**A team box:** install with `--team`, then `sudo frostline team add NAME` for each person (the account must exist). People,
invites, limits and isolation: [docs/team.md](../../docs/team.md). Team members are trusted: add only people to whom you would
give a shell on the box ([SECURITY.md](https://github.com/crowd-volt/frostline/blob/main/SECURITY.md)).

Each account's service is the user unit `frostline-serve.service`. `frostline connect` or an invite switches it on, and upgrades restart it. To switch
it off, as that account: `systemctl --user disable --now frostline-serve.service`.

### How a laptop reaches the box

ssh (`frostline connect`, a one-person box), a tailnet, or a VPN or private network; never the public internet. The steps for each:
[docs/laptop.md](../../docs/laptop.md#how-the-laptop-reaches-the-box).

### Updates

On a laptop: [docs/laptop.md](../../docs/laptop.md#updating). On the box, run `frostline down --all` in each account,
then `frostline update`; for a kit you choose and for rollback see `ALPHA-UPDATE.md`
(`frostline update --from KIT.tar --sha256 HEX`, `frostline update --rollback`).

## Limits

- Apps run in software on Linux. Some frameworks draw wrong or not at all. The camera shows a picture, a video file,
  a QR code or a test pattern (`frostline device camera set`), not a webcam.
- WebGL in web views (three.js, 3D product viewers) starts off. When an app asks for it, `look` says so: run
  `frostline relaunch`, which restarts the device with WebGL on (with a live `net forward` or a recording it says to run
  `down` and `up` yourself), and the app starts with it from then on. `up APP --variant webgl` turns it on from the
  first launch, `--variant nowebgl` turns it off; either is saved for the app, and `frostline status` and
  `frostline app list` show it.
- Speed, density and compatibility figures, with the kit each was measured on: [ALPHA-KNOWN-ISSUES.md](ALPHA-KNOWN-ISSUES.md),
  "Compatibility, speed and density".
- A laptop login covers driving devices, adding apps, forwarding and MCP. Some commands are box-only for now.
- The macOS and Linux laptop programs ship in the kit. The install line has not been run on an Intel Mac.

Read [ALPHA-KNOWN-ISSUES.md](ALPHA-KNOWN-ISSUES.md) before you rely on Frostline.

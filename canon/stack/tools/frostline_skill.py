"""frostline_skill.py: the reference guides (`frostline help TOPIC`) shipped with the kit. The agent cheat sheet itself
(docs/agent/SKILL.md) is printed or installed by the Go front: `frostline mcp skill`."""


# The reference guides (`frostline help TOPIC`). They live here, in a tool the kit already ships, so a tools-only release carries them;
# tests/test_help_guides.py runs the documentation checker over this text as it does over SKILL.md.
GUIDES_MD = r'''# Frostline reference guides (read with `frostline help TOPIC`)

Moved out of SKILL.md so the page an agent reads on every turn stays short. Each `## guide: NAME` is one topic.

## guide: record

_6. Record, and step an animation frame by frame_

```sh
frostline record /tmp/take --seconds 5 --video                # every presented frame, its time, video.mp4
frostline record /tmp/take3x --native --seconds 5 --video     # at the app's own scale (3x by default)
frostline record /tmp/anim1 --seconds 5 --background          # then the input that starts the animation
frostline tap "Open"
frostline record --stop /tmp/anim1                            # frames/, summary_line
frostline frame freeze                                    # every frame, at any load: hold the app's clock
frostline tap 200 400                                     # by point; it plays as you step
frostline frame step 60 --scale native --out /tmp/film        # one sharp PNG per 1/60 s; without --scale 402x874
frostline frame resume
```

- An action returns when it took effect; the next look or action waits for the screen to settle; `--settle` to wait inside the call. Start the take before the input.
- Drawing is on the CPU, so frames can drop at real speed; `frame step` draws every one. `up --time-scale N` (device clocks at 1/N) is deprecated.
- `--slowmo N` captures strip + motion and requires matching `--time-scale N`. The installed CLI writes recordings where you have access. In execute, use `d.record({target, during})` for a region, `d.record({layers: true, analyze: {elements: ["Card"]}, during})` for its curve fits. Use `d.artifacts.list()` and `d.artifacts.read(id, {range: {offset: 0, length: 65536}})` across runs. `frostline record /tmp/take2 --seconds 5 --start-on-motion --background` starts the clock at the first new frame; `frostline record --status /tmp/take2` says state, frames written and last present age; a take in which the screen never changed is the error `still` (exit 17, the take is kept, `--min-frames 1` allows it); `record --stop DIR` on a take that has already ended prints its result again with `already_ended: true`. `--video` writes `video.mp4`, which opens in QuickTime, browsers and Slack.
- `frostline record /tmp/take --seconds 5 --strip` also writes a contact sheet (`--strip-every`, `--strip-count`). A `--native` take's summary has `pace` and `pace_line`: frames presented against a 60 fps motion, the longest hold, and what to try.
- Sound: `record --video` carries it. No sound = nothing captured.
- Frame rate, memory and CPU: `frostline frame stats --seconds 5`. The app's own frame rate is there for an app that draws with Metal (games, Flutter), in every launch, with no flag; the `display` numbers are what the screen showed, not the app's rate.

## guide: motion

_7. Motion: what moved, how, and whether it stuttered_

```sh
frostline record /tmp/m --layers --background    # the app's per-frame layer export rides with the take (--slowmo, --element too)
frostline tap "Show card"; frostline wait --still
frostline record --stop /tmp/m                   # moved[] labels and ids, presented, missed; next: record analyze
frostline record analyze /tmp/m                  # what moved, most first
frostline record analyze /tmp/m --element "Card" --plot /tmp/card.png
frostline record analyze /tmp/m --element "Card" --timeline --fields cx,cy,opacity
frostline record analyze /tmp/m --stutter        # app-clock gaps during main-thread hitches
```

- `--element` takes an accessibility label, text or identifier, or a layer id from `record --stop`'s `moved`. Unlabelled layers (script-driven UIs, SwiftUI) show `within`: the nearest labelled ancestor.
- `record analyze --element` cuts each changing channel (cx, cy, w, h, opacity, sx, sy, rot) into moves and fits each: `linear`, `cubic-bezier` (control points, named when close to a standard curve) or `spring` (damping_ratio, response_s, overshoot_pct), with `duration_s`, `settle_s`, `residual_rms`; `truncated` when the export ended mid-move.
- Motion driven on the main thread (JS, SwiftUI state) is sampled once per app frame; a main-thread hitch leaves a gap, which is what `--stutter` reports. Layers per frame are capped at 2000.
- In execute, `d.record({layers: true, analyze: {elements: ["Card"], stutter: true}, during: () => d.tap("Show card")})` returns the same fits for at most 5 elements within 2 s. With `keep: true` the take is its `artifact`: `frostline artifacts save ID take.tar`, `tar -xf take.tar -C DIR`, then `record analyze DIR` reads the rest; without `keep` the take is dropped.

## guide: test

_8. Tests (XCTest, XCUITest)_

```sh
frostline test xctest path/to/test-products --list --json             # identifiers; works without Xcode files
frostline test xctest path/to/test-products --junit ./junit.xml --json # run the .xctestrun next to it
frostline test xctest path/to/test-products --target MyAppUITests --max-iterations 6
frostline test xctest --headless path/to/MyAppTests.xctest --only MyTests/testLogin   # logic bundle, no host app
```

- Running tests needs Xcode's XCTest files **once per machine**, copied from a Mac with Xcode 26.6 or later: `sudo bash /opt/frostline/install/install.sh --yes --xctest-platform DIR`, where DIR is a copy of `Xcode.app`. Without them, only `--list`.
- Test products come from a Mac (`xcodebuild build-for-testing`) or a Linux build; you need the `.xctestrun`.
- UI tests: first test ~2 min, later runs ~35 s. Each session ends at `--minutes` (default 10, up to 1440), so split long suites: `--max-tests-per-session N|auto`. XCUITest sees and answers system alerts.
- `--clear-state` works on `up`, `relaunch` and `test`; it also removes the app's keychain items (`--keep-keychain` keeps them). `relaunch --clear-state` keeps the running device's map and trust caches of the same app; `up --clear-state` starts a cold device.
- Maestro: `frostline test flow app.yaml --env-file secrets.env --app-id BUNDLE_ID` supports runFlow, retry, `${VAR}`, stopApp, copyTextFrom and assertTrue. Waits inside a flow are conditions (`extendedWaitUntil`, `assertVisible`), not sleeps. Env files are mode 600; values are redacted.
  Frostline flows can require a label to appear before it disappears with `extendedWaitUntil: {notVisible: Loading, appearWithin: 2000, timeout: 10000}`. Durations are in app milliseconds. `assertNotVisible` and `notVisible` fail while a part of the app cannot be read (it answers too slowly), because the label may be there; so does `when: {notVisible: …}`. `allowUnread: true` beside them accepts that.

## guide: update

_10. Update and roll back (run as the admin user, without sudo)_

```sh
frostline update                              # is there a newer release? Changes nothing for you: a person decides, then --yes (~2-3 min)
frostline update --list                       # active kit and the kits kept
frostline update --from ./frostline-kit.tar --sha256 HEX   # a kit you name; apps and their data are kept
frostline update --rollback                   # back to the previous kit (only if update --list shows one)
frostline --version
```

## guide: mcp

_12. MCP (an agent on your machine, the device on the box)_

- On a laptop that has logged in, run `frostline mcp install --device NAME` (`frostline mcp --connect` on the box prints that line). It adds the server to Claude Code (with the agent skill), Codex and Cursor, whichever are there; `--dry-run` only shows the change. Restart the agent afterwards.
- Without a laptop login, over ssh: `claude mcp add frostline -- ssh USER@BOX frostline mcp`.
- The tools are `execute` (a JavaScript or TypeScript script against your device) and `search` (its operations and their types; the resource `frostline://run/fl.d.ts` has them all). There is no tool per CLI verb. A server started on a laptop login adds tools that run on the laptop, such as `net`; its tool list names them.
- A call that fails throws a `FrostlineError` (`code`, `message`, `next`); catch what you can act on. Wait with `d.wait`, check with `d.expect` and `d.look`.
- `execute({file: PATH})` runs a check file. With a laptop login the path is on the laptop; over ssh the server and the path are on the box.
- One connection is one agent session. Calls that name no device go to `--device NAME`, or to the session's own device, which goes down 120 s after a disconnect (`--grace S`, `--keep`). Reconnect with `--session ID` within the grace.
- Never put a secret value in a script: agents log tool arguments.

## guide: shared

_14. A shared box (several people)_

- **Team members are trusted.** Each member runs their own core, state (`~/.local/state/frostline`), apps, devices and
  serve under their own Unix account; the OS separates them like shell accounts on a shared host. Only add people you'd
  give shell access on the box.
- Your default device is yours and `frostline app add` installs into your own state. Device reads require ownership.

## guide: releases

_15. What ships in which release_

`frostline --version` names your release. Verbs and options newer than it are refused with a usage error and a hint.

| Since | Verbs and options |
|---|---|
| 0.1 | One path per operation (CLI = Code Mode): `app add\|list\|remove`, `device list\|types\|claim\|open-url`, `state list\|clear\|save\|restore\|rm\|push`, `frame freeze\|step\|resume\|status\|stats`, `net forward\|probe\|status`, `test xctest\|flow`, `gesture`, `token`, `doctor`, `autopsy`; old names are removed and print their replacement; one per-user core tenancy model (no service user) |
| 4.37.6 | `wait --for`; `look`; `down --all --wait`; `run show` / `run list`; `logs --run`, `--service`, `--launcher`; `gc`; `--deadline` on every verb; `status` `progress` during a launch; `help first-hour`; `report` hides typed text and `--app-arg` values; `record --status`, `--start-on-motion`, `--min-frames`, `--stop` on an ended take; `tap --strict`; `test flow --strict`; `expect --pixel`; `up --timezone`; exit 17 `still`, 18 `no-effect` |
| 4.37.5 | `expect`; `--expect-visible` / `--expect-gone` / `--expect-change` / `--expect-navigated` on input verbs; time units and `help time`; `help VERB`, `help --all`, `help --json`; `up --minutes N` (1 to 1440); `record --native` |
| earlier | everything else on this page |

Flow secrets are redacted from text and reports. Screenshots and videos can still show secret pixels.

## guide: check

_Setup check_

```sh
frostline doctor --json      # this machine: CPU, disk floor, runtime, kit, systemd --user, every host tool a verb needs; read nested *.usable fields in `selftest`, not only top-level ok
frostline device list --json                 # what is up: devices, apps, time left, leftover processes; a row with standby: true is a warm-pool standby, not yours
frostline gc                        # disk: lists what can be removed (old run records); its last line is the command that removes it
frostline setup --status --json     # iOS runtime installed?
frostline status --json             # a session running? state, run dir, remaining_s
frostline app list --json               # apps you can `up` by name
```

- Runtime missing: the admin runs the kit installer (`sudo bash ./install-RELEASE.sh --yes`); you cannot fix it from the CLI.
- `up` refused with `why: metal`: the app draws with Metal and the machine lacks part of it (`missing`). Fix is its `next` (`sudo apt install ...`; ask the user, it needs sudo); its `instead` launches it anyway with that part off.
- `record --video` needs `ffmpeg` on PATH (`sudo apt install ffmpeg`). Without it `summary.video` is null.

## guide: trouble

_When something goes wrong_

```sh
frostline autopsy --json                      # explain the last launch
frostline run show --json                     # the last run as one object: how it started, how it ended, which logs it kept
frostline logs --native --tail 40             # app stderr; --grep Error; --js for the app's JavaScript console
frostline logs --run last --native --tail 40  # the same for a run that has ended (run list names older ones)
frostline logs --service list                 # device services that logged; --launcher = what the launcher wrote
frostline status --json                       # is the session still there, and for how long
frostline report --out /tmp --json            # scrubbed .tar.gz bug bundle; prints its path
```

- Every error says why and what to run next (`next`, one whole command; `hint` says the rest in words). Where the `hint` says "a person decides this" or "ask the person …" you pass it on, never run it unasked: it changes the machine for all on it. A failed launch says the launcher's own last line. An `error` without `next`: `frostline status`, then `autopsy` or `doctor`.
- `error: disk` (exit 9, free space is under the floor `doctor` shows): `frostline gc` lists what can go and ends with the command that deletes exactly that (`touch RUN/PINNED` keeps a run).
- `autopsy` lists the app's own errors first; known runtime noise comes last.
- `report` writes the bundle where you are (or `--out DIR`) as your file. It never uploads; give the path to the user.
- A command that hangs: every verb takes `--deadline S` (wall seconds) and fails with `timeout` (exit 5) instead. `--deadline` is the whole command's host-seconds limit and the only option of its kind (it is not listed in each verb's help); on verbs that wait for a condition (`expect`, `wait`) `--timeout` is that condition's own limit. To bound an `--expect-*` check use `--expect-timeout`, a label wait `--wait`.
## guide: media

_Photos, videos, contacts and other fixtures for an app_

```sh
frostline device media add beach.jpg clip.mov people.vcf        # the device's Photos library and contacts, as simctl addmedia
frostline state push MyApp beach.jpg --to files                 # On My iPhone: the app's document picker lists it
frostline state push MyApp seed.json "Library/Application Support/seed.json" --to home
```

- `device media add` puts JPEG, PNG, GIF and HEIC photos, MOV and MP4 videos into the device's Photos library and the contacts of vCard (.vcf) files into its contacts, up to 12 files a call. The app's photo picker (PHPicker), PhotoKit and CNContactStore see them; the app still asks for photos or contacts access as on iOS (`frostline device privacy grant APP photos` answers it). They stay with the device across relaunch and `down`/`up`; `up --clear-state` starts empty. A second add adds the files again.
- `state push` puts any other file where the app reads it: `--to documents` (the default) is the app's Documents, `--to files` is On My iPhone (the app's document picker), `--to home` takes a path inside the app's home.
- The source is read with your permissions; `-` reads a tar on stdin. For whole app data (a logged-in state) use `frostline state save` and `state restore`, or `frostline --device SRC fork NEW` (a running device's app data, as of now).

'''

GUIDE_TOPICS = ('record', 'motion', 'test', 'update', 'mcp', 'shared', 'releases', 'check', 'trouble', 'media')
# Topics that are not verbs (`frostline help TOPIC` prints only the guide), and the words an agent tries for one of them (team box
# 11-26: `help media` and `help photos` were refused as `no verb`).
TOPICS_NOT_VERBS = ('motion', 'shared', 'releases', 'check', 'trouble', 'media')
GUIDE_ALIASES = {'photos': 'media', 'photo': 'media', 'videos': 'media', 'video': 'media', 'contacts': 'media', 'fixtures': 'media'}


def guide(topic, root=None):
    """Return the text of one reference guide, or None for an unknown topic."""
    topic = GUIDE_ALIASES.get(topic, topic)
    if topic not in GUIDE_TOPICS:
        return None
    out, keep = [], False
    for line in GUIDES_MD.splitlines():
        if line.startswith('## guide: '):
            keep = line[len('## guide: '):].strip() == topic
            continue
        if keep:
            out.append(line)
    text = '\n'.join(out).strip('\n')
    return text or None

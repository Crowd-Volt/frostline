"""frostline_skill.py: `frostline skill`, the agent cheat sheet shipped with the kit (docs/agent/SKILL.md).

  frostline skill                    print where SKILL.md and AGENTS.md are
  frostline skill --install          copy SKILL.md to ~/.claude/skills/frostline/SKILL.md (Claude Code's skill folder)
  frostline skill --install --dir D  copy it to D/SKILL.md instead

It reads only the kit's docs and writes only the destination you name. From another account the client runs it as you
(frostline_client.py), so --install writes into your home, not the service user's.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path


def kit_root():
    """The kit (or repo canon/) root: stack/tools/../.. ; FROSTLINE_HOME when this file is not inside a kit."""
    here = Path(__file__).resolve().parents[2]
    if (here / 'docs/agent/SKILL.md').is_file():
        return here
    return Path(os.environ.get('FROSTLINE_HOME') or '/opt/frostline')


def skill_paths(root=None):
    root = Path(root) if root else kit_root()
    return {'skill': root / 'docs/agent/SKILL.md', 'agents': root / 'docs/agent/AGENTS.md'}


# The reference guides (`frostline help TOPIC`). They live here, in a tool the kit already ships, so a tools-only release carries them;
# tests/test_help_guides.py runs the documentation checker over this text as it does over SKILL.md.
GUIDES_MD = r'''# Frostline reference guides (read with `frostline help TOPIC`; the MCP `help` tool takes `verb: TOPIC`)

Moved out of SKILL.md so the page an agent reads on every turn stays short. Each `## guide: NAME` is one topic.

## guide: record

_6. Record, and slow time down for animations_

```sh
frostline record /tmp/take --seconds 5 --video                # every presented frame, its time, video.mkv
frostline record /tmp/take3x --native --seconds 5 --video     # at the app's own scale (3x by default), 4.37.5
frostline down; frostline up MyApp --time-scale 8 --json      # device clocks at 1/8; set at up only
frostline record /tmp/anim1 --seconds 2 --background --slowmo 8   # refuses (with next) unless the session runs at 8
frostline tap-label "Open" --no-settle                        # trigger the animation
frostline record --stop /tmp/anim1                            # frames/, strip.png, motion/, summary_line
```

- Drawing is on the CPU, so frames can drop at real speed; `--time-scale N` (2..1000, 3..8 typical) lets every frame render.
- `--slowmo N` captures strip + motion and requires matching `--time-scale N`. The installed CLI writes recordings where you have access. In execute, use `d.watch({target, during})` for region motion. Use `fl.artifacts.list()` and `fl.artifacts.read(id, {range: {offset: 0, length: 65536}})` across runs. `frostline record /tmp/take2 --seconds 5 --start-on-motion --background` starts the clock at the first new frame; `frostline record --status /tmp/take2` says state, frames written and last present age; a take in which the screen never changed is the error `still` (exit 17, the take is kept, `--min-frames 1` allows it); `record --stop DIR` on a take that has already ended prints its result again with `already_ended: true` (4.37.6). To share MP4, add `--video-format mp4`. Add `--trim-idle 1.5` to cap individual still holds in the encoded video at 1.5 app seconds. The take keeps its original frame timings.
- `frostline strip DIR --every 100 --from 0 --to 800 --element "Card"` recuts or crops a recording (element crops need motion). A `--native` take's summary has `pace` and `pace_line`: frames presented against a 60 fps motion, the longest hold, and the `--time-scale` to try. One command from a flow to a clip: `frostline capture /tmp/clip --app MyApp --flow pan.yaml --fps 60` (rehearses, picks the time scale, records, encodes; `--setup FLOW --check "visible:Search"` reaches a screen first), 4.37.6.
- Audio: `frostline audio --window 1 --json` (stats); `audio --mux DIR --out take.mp4`. No sound = nothing captured.
- Frame rate, memory and CPU: `frostline stats --seconds 5` (4.37.6). The app's own frame rate needs a Metal app started with `frostline up Game --framestats`; the `display` numbers are what the screen showed, not the app's rate.

## guide: motion

_7. Motion: what moved, how, and whether it stuttered_

```sh
frostline motion start                           # or record --motion / --slowmo
frostline tap-label "Show card"; frostline wait-stable
frostline motion stop /tmp/m                     # moved[] labels and ids; next: analyze
frostline motion analyze /tmp/m --element "Card" --plot /tmp/card.png
frostline motion timeline /tmp/m --element "Card" --fields cx,cy,opacity
frostline motion stutter /tmp/m                  # app-clock gaps during main-thread hitches
```

- `--element` takes an accessibility label, text or identifier, or a layer id from `motion list`. Unlabelled layers (script-driven UIs, SwiftUI) show `within`: the nearest labelled ancestor.
- `analyze` cuts each changing channel (cx, cy, w, h, opacity, sx, sy, rot) into moves and fits each: `linear`, `cubic-bezier` (control points, named when close to a standard curve) or `spring` (damping_ratio, response_s, overshoot_pct), with `duration_s`, `settle_s`, `residual_rms`; `truncated` when the export ended mid-move.
- Motion driven on the main thread (JS, SwiftUI state) is sampled once per app frame; a main-thread hitch leaves a gap, which is what `stutter` reports. Layers per frame are capped at 2000 (`motion start --layers N`).

## guide: test

_8. Tests (XCTest, XCUITest)_

```sh
frostline test path/to/test-products --list --json             # identifiers; works without Xcode files
frostline test path/to/test-products --junit ./junit.xml --json # run the .xctestrun next to it
frostline test path/to/test-products --target MyAppUITests --max-iterations 6
frostline test --headless path/to/MyAppTests.xctest --only MyTests/testLogin   # logic bundle, no host app
```

- Running tests needs Xcode's XCTest files **once per machine**, copied from a Mac with Xcode 26.6 or later: `frostline setup --derive --xctest-platform DIR`, where DIR is a copy of `Xcode.app`. Without them, only `--list`.
- Test products come from a Mac (`xcodebuild build-for-testing`) or a Linux build; you need the `.xctestrun`.
- UI tests: first test ~2 min, later runs ~35 s. A UI session stops at 60 min, so split long suites: `--max-tests-per-session N|auto`. XCUITest sees and answers system alerts (4.37.5).
- `--clear-state` works on `up`, `relaunch` and `test`; it also removes the app's keychain items (`--keep-keychain` keeps them).
- Maestro: `frostline flow app.yaml --env-file secrets.env --app-id BUNDLE_ID` supports runFlow, retry, `${VAR}`, stopApp, copyTextFrom and assertTrue. Waits inside a flow are conditions (`extendedWaitUntil`, `assertVisible`), not sleeps. Env files are mode 600; values are redacted.
  Frostline flows can require a label to appear before it disappears with `extendedWaitUntil: {notVisible: Loading, appearWithin: 2000, timeout: 10000}`. Durations are in app milliseconds.

## guide: update

_10. Update and roll back (run as the admin user, without sudo)_

```sh
frostline update --list                       # active kit and the kits kept
frostline update --from ./frostline-kit.tar --sha256 HEX   # apps and their data are kept; ~2-2.5 min first time
frostline update --rollback                   # back to the previous kit (only if update --list shows one)
frostline --version
```

## guide: mcp

_12. MCP (an agent on a laptop, the device on the Linux machine)_

- After installing the laptop client, run the command printed by `frostline mcp --connect`: `frostline mcp install --client claude --device NAME`. It registers the MCP server and installs this skill in Claude Code. Every tool takes `device`; each tool's
  description ends with one working example. The tools mirror the verbs: `up`, `ui_tree`, `tap_label`, `wait_for`, `expect`
  (4.37.5), `record`, `logs`, `doctor`, `report`, `down`, and `help` (the whole CLI as JSON, or `verb: "time"`).
  Start with `first_hour` (4.37.6): the first-hour path as tool calls.
  4.37.6: `look`, `wait`, `stats`, `ps`, `down_all`, `run_show`, `run_list`, `gc_plan`, and `logs` with `run` / `service`; input tools take `strict` / `no_wait` and return `effect`, `wait_stable` takes `or_after`, `expect` takes `pixel`, `record` takes `start_on_motion`, `up` takes `timezone`.
- Same rules as the CLI: wait with `wait` / `wait_for` / `find` + `wait`, check with `expect` and `look`, read `ok` / `error` / `next`.
- Paths in arguments are paths on the Linux machine, not on yours. Secrets: `up secrets_file=` an absolute 0600 JSON path
  there + `secret_env: ["VAR=NAME"]`. Never put a secret value in a tool argument (clients log them).

## guide: shared

_14. A shared box (several people)_

- **Team members are trusted.** Team mode keeps members from tripping over each other (own devices, own apps, refusals
  on others' devices), but any member's app or tool code can read shared state. Only add people you'd give admin access.
- Your default device is yours and `add` files `you/NAME`. Device reads require ownership.

## guide: releases

_15. What ships in which release_

`frostline --version` names your release. Verbs and options newer than it are refused with a usage error and a hint.

| Since | Verbs and options |
|---|---|
| 4.37.7 | `client` installs the laptop CLI on kits that include it. `mcp install` registers Claude Code and copies the skill. |
| 4.37.6 | `wait --for`; `look`; `stats` and `up --framestats`; `ps`; `down --all --wait`; `run show` / `run list`; `logs --run`, `--service`, `--launcher`; `gc`; `ui-tree --text`; `doctor --host` lists the disk floor and host tools; MCP `look`, `wait`, `stats`, `ps`, `down_all`, `run_show`, `run_list`, `gc_plan`; `--deadline` on every verb; `status` `progress` during a launch; a flow result says when it left its device up; `help first-hour` and MCP `first_hour`; `report` hides typed text and `--app-arg` values in the call record; `capture`; `record --status`, `--start-on-motion`, `--min-frames`, `pace_line` in a native take's summary, `--stop` on an ended take; `--strict` / `--no-wait` / `--settle-timeout` on input verbs and `effect` in their result; `wait-stable --or-after`, `--region`, `--ignore`, `--whole`; `expect --pixel`; `flow --strict`; `up --timezone`; `ready_by: system-alert`; exit 17 `still`, 18 `no-effect` |
| 4.37.5 | `expect`; `--expect-visible` / `--expect-gone` / `--expect-change` / `--expect-navigated` on input verbs; time units and `help time`; `help VERB`, `help --all`, `help --json`; `--timeout` on every verb; `up --minutes N` (1 to 1440); `record --native`; MCP `expect` and `help` |
| earlier | everything else on this page |

Flow secrets are redacted from text and reports. Screenshots and videos can still show secret pixels.

## guide: check

_Setup check_

```sh
frostline doctor --host --json      # this machine: CPU, disk floor, runtime, every host tool a verb needs
frostline ps --json                 # what is up: devices, apps, time left, leftover processes
frostline gc --dry-run              # disk: what can be removed (old run records); gc --yes removes exactly that list
frostline setup --status --json     # iOS runtime installed?
frostline status --json             # a session running? state, run dir, remaining_s
frostline apps --json               # apps you can `up` by name
frostline selftest --json           # deeper check; read nested *.usable fields, not only top-level ok
```

- Runtime missing: the admin runs the kit installer (`sudo bash ./install-canon4.NN.sh --yes`); you cannot fix it from the CLI.
- `selftest` with `msl_source_compilation.usable: false`: apps that compile Metal shaders at run time draw blank. Fix is `sudo apt install clang-19 llvm-19 llvm-19-dev` (ask the user; it needs sudo).
- `record --video` needs `ffmpeg` on PATH (`sudo apt install ffmpeg`). Without it `summary.video` is null.

## guide: trouble

_When something goes wrong_

```sh
frostline doctor --json                       # explain the last launch; --host checks the machine instead
frostline run show --json                     # the last run as one object: how it started, how it ended, which logs it kept
frostline logs --native --tail 40             # app stderr; --grep Error; --js for the app's JavaScript console
frostline logs --run last --native --tail 40  # the same for a run that has ended (run list names older ones)
frostline logs --service list                 # device services that logged; --launcher = what the launcher wrote
frostline status --json                       # is the session still there, and for how long
frostline report --out /tmp --json            # scrubbed .tar.gz bug bundle; prints its path
```

- Every error says why and what to run next (`next`). A failed launch says the launcher's own last line. An `error` without `next`: `frostline status`, then `doctor`.
- `error: disk` (exit 9, free space is under the floor `doctor --host` shows): `frostline gc --dry-run`, then `frostline gc --yes` (`touch RUN/PINNED` keeps a run).
- `doctor` lists the app's own errors first; known runtime noise comes last.
- `report` writes the bundle where you are (or `--out DIR`) as your file. It never uploads; give the path to the user.
- A command that hangs: every verb takes `--deadline S` (wall seconds) and fails with `timeout` (exit 5) instead. On verbs that wait for a condition (`wait-for`, `expect`, `wait`, `wait-stable`) `--timeout` is that condition's limit; on the others it is the same option as `--deadline`. To bound an `--expect-*` check use `--expect-timeout`, a label wait `--wait` (4.37.6; `--timeout` alone since 4.37.5).
## guide: media

_Photos, videos, contacts and other fixtures for an app_

```sh
frostline push-file MyApp beach.jpg --to files                 # On My iPhone: the app's document picker lists it
frostline push-file MyApp clips/ --to files                    # a whole folder (end DEST with / to name a folder)
frostline push-file MyApp people.vcf                           # the app's Documents (Files > On My iPhone > MyApp)
frostline push-file MyApp seed.json "Library/Application Support/seed.json" --to home
```

- `push-file` is the way to give an app photos, videos, contacts (a .vcf) or any other file: put it where the app reads it. `--to documents` (the default) is the app's Documents, `--to files` is On My iPhone, `--to home` takes a path inside the app's home.
- There is no photo library or contacts verb: the system Photos library and contacts store cannot be filled from the CLI. Test the import path the app offers (a document picker, Files) with files pushed `--to files`.
- The source is read with your permissions; `-` reads a tar on stdin. For whole app data (a logged-in state) use `frostline snapshot save` and `snapshot restore`, or `frostline up APP --from DEVICE`.

'''

GUIDE_TOPICS = ('record', 'motion', 'test', 'update', 'mcp', 'shared', 'releases', 'check', 'trouble', 'media')
# Topics that are not verbs (`frostline help TOPIC` prints only the guide), and the words an agent tries for one of them (team box
# 11-26: `help media` and `help photos` were refused as `no verb`).
TOPICS_NOT_VERBS = ('shared', 'releases', 'check', 'trouble', 'media')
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


def default_dest():
    return Path.home() / '.claude/skills/frostline'


def run(argv, root=None, json_out=True):
    ap = argparse.ArgumentParser(prog='frostline skill', description='the agent cheat sheet shipped with this kit')
    action = ap.add_mutually_exclusive_group()
    action.add_argument('--print', action='store_true', help='write the shipped skill to stdout')
    action.add_argument('--install', action='store_true', help='copy SKILL.md into a skills folder (default ~/.claude/skills/frostline)')
    ap.add_argument('--dir', help='with --install: the folder to copy SKILL.md into')
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    p = skill_paths(root)
    out = {'ok': True, 'cmd': 'skill', 'skill': str(p['skill']), 'agents': str(p['agents'])}
    if not p['skill'].is_file():
        out.update(ok=False, error='not-found', message='no SKILL.md at %s' % p['skill'],
                   next='set FROSTLINE_HOME to the unpacked kit')
        return _emit(out, json_out, 7)
    if a.dir and not a.install:
        out.update(ok=False, error='usage', message='--dir goes with --install', next='frostline skill --install --dir %s' % a.dir)
        return _emit(out, json_out, 2)
    if a.print:
        sys.stdout.buffer.write(p['skill'].read_bytes())
        return 0
    if a.install:
        dest = Path(a.dir).expanduser() if a.dir else default_dest()
        try:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p['skill'], dest / 'SKILL.md')
        except OSError as e:
            out.update(ok=False, error='permission', message='could not write %s: %s' % (dest / 'SKILL.md', e.strerror or e),
                       next='frostline skill --install --dir A_WRITABLE_DIR')
            return _emit(out, json_out, 1)
        out['installed'] = str(dest / 'SKILL.md')
    else:
        out['next'] = 'frostline skill --install   (Claude Code: ~/.claude/skills/frostline/SKILL.md)'
    return _emit(out, json_out, 0)


def _emit(out, json_out, code):
    if json_out:
        print(json.dumps(out))
    elif out['ok']:
        print(('Installed %s' % out['installed']) if out.get('installed') else 'Skill:  %s\nAgents: %s' % (out['skill'], out['agents']))
        if out.get('next'):
            print('  Next:  %s' % out['next'])
    else:
        sys.stderr.write('x %s\n  Next:  %s\n' % (out['message'], out['next']))
    return code


if __name__ == '__main__':
    args = [x for x in sys.argv[1:] if x != '--json']
    sys.exit(run(args, json_out=not sys.stdout.isatty() or '--json' in sys.argv))

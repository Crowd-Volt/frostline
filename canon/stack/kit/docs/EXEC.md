# frostline exec: headless tool mode

Lab 3 v48 (2026-11-10), exec-named guest paths lab 3 v50. **M** = MEASURED on lab 3, **I** = INFERRED.

`frostline exec` runs one simulator-runtime Mach-O to completion on a device that is already up: no DisplayHost of its
own, no install, no LaunchServices registration. stdin, stdout, stderr and the exit status are the tool's. It is the
runtime's generic way to run a command-line tool inside iOS 26.5 23F77 (a storyboard compiler, a Core Data model
compiler, an XCTest logic-test run), and nothing in it is specific to any one tool.

```
frostline exec [--device D] [--map HOST[:/GUEST]]... [--env K=V]... [--timeout S] [--cwd GUEST] [--up [APP]]
               [--json] [--report FILE] [--diag FILE] [--tls-guard] [--no-subst] [--umask OCTAL] -- PROGRAM [ARGS...]
frostline exec --check [--device D] [--json]          0 = a device is up and ready for exec; 125 = not (one line why)

frostline test --headless TARGET [--target NAME] [--only Class[/method]]... [--junit FILE] [--timeout S] [--up [APP]] [--json]
```

## Contract

| | |
|---|---|
| **PROGRAM** | an arm64 simulator Mach-O: a mapped guest path (`/work/bin/tool`), a runtime path (`/usr/...`, `/System/...`, looked up in the device's runtime view), or a host path. Ad-hoc signed, unsigned or with a broken signature: all run, nothing checks the signature (**M**: a signed binary with one byte of `__cstring` changed runs). |
| **stdio** | the tool's own file descriptors, inherited: binary-safe, pipe-friendly, unbuffered by exec. Darling's and mldr's own diagnostics never reach them (L3-0271); they go to a per-run file under `STATE/tmp/frostline-exec/`, kept when the tool fails and named in the one stderr line exec then prints. Since L3-0281 no process writes them through its live fd 1 or 2 (see "Darling diagnostics" below). |
| **exit status** | the tool's. 128+N when it died of signal N (one line on stderr says which). 124 after `--timeout` (the tool and every descendant are killed by exact PID). 125 = exec could not run it (no device up, bad `--map`, ...), with one line on stderr. 126 = PROGRAM is not an arm64 Mach-O. 127 = PROGRAM not found. |
| **--map HOST** | (v50) shows host directory HOST inside the device under a name exec picks: `/fl-<first 16 hex of sha256(resolved HOST)>`. The same host directory always gets the same name (concurrent execs share it), different ones never collide, so parallel jobs with their own output directories need no `/work1..N` bookkeeping. Names starting `/fl-` are reserved for this. **M**: 16 parallel jobs, 16 distinct names, 0 leftovers. |
| **--map HOST:/GUEST** | shows host directory HOST at `/GUEST` inside the device: a link in the device prefix (`PREFIX/GUEST -> /Volumes/SystemRoot/HOST`), removed when the last exec using it ends. GUEST is one top-level name. Concurrent execs share a GUEST only for the same HOST; another HOST on a busy GUEST is refused (exit 125, "use another guest name"). The first map is the working directory unless `--cwd` names another. A HOST whose own name contains `:/` needs this form. |
| **where the maps are** | (v50) the tool gets `FROSTLINE_MAP` (the first map's guest path) and `FROSTLINE_MAP0`..`FROSTLINE_MAPn` (in `--map` order, both forms), and `{MAP}` / `{MAP0}`..`{MAPn}` in PROGRAM, ARGS, `--cwd` and `--env` values are replaced by the same paths before anything runs (`{MAPn}` past the last map: exit 125). `--no-subst` leaves the text alone. The `--json` summary has `guests` (host -> guest). |
| **cleanup** | (v50) the last exec using a map removes its link and its lock file; a link left by an exec that was killed (SIGKILL, no cleanup) is removed by the next exec that takes maps on that device (`swept` in its summary). |
| **writes** | Landlock (the launch's own write boundary, `arm-cpu-query/source_guard.py`): the tool may write the mapped directories, the device prefix (its tmp, home and caches) and `STATE/tmp`, nothing else. NoNewPrivs. The tool runs as the user the CLI runs as: on the lab route that is you; on an installed kit it is the service user, and the `frostline` command stages your maps so the files you get back are yours (see "Installed kit"). |
| **--check** | (v50) exit 0 when a device is up, ready and has a launch record exec can use; 125 with one line otherwise. It runs nothing in the runtime (the runtime has no `/usr/bin/true`, so a tool probe gave 127). |
| **errors** | (v50) every failure of exec itself is exit 125 and one `frostline exec: ...` line, never a Python traceback: a map or PROGRAM the CLI's user cannot read says so and names the directory it cannot enter. |
| **argv[0]** | the host form `/Volumes/SystemRoot/<host path>` (mldr opens a host path). Tools that locate resources from their own path work with it. |
| **child programs** | (v52, L3-0296) the tool may `execv`/`execve` another Darwin program: a mapped guest path, a runtime path, a host path. **M**: `execv` of a Mach-O in a mapped directory runs it with its argv and exit status (it gave ENOENT before: the server's mldr path, `LIBEXEC_PATH/usr/libexec/darling/mldr`, exists only inside the device's mount namespace; libsystem_kernel now re-executes the process's own mldr with its launch keys). (v53, L3-0300 + L3-0302) **`fork` and `posix_spawn` work too.** **M**: a fork child runs and exits with its own status, fork + `execv` runs the mapped program with its argv and exit status, `posix_spawn` runs it; 16 parallel exec jobs (8 plain, 4 `posix_spawn`, 4 fork + `execv`) all pass with no leftover processes. Three causes, all Darling's: Yama does not carry mldr's `PR_SET_PTRACER_ANY` over a fork, and an exec'd tool runs in the caller's namespaces, so darlingserver could not read the child's memory (`process_vm_readv` EPERM); the child's first MIG call (`mach_init`'s bootstrap-port query) used the parent's reply port name, absent from its new IPC space (`MACH_SEND_INVALID_REPLY`, exit 133); `posix_spawn` called Darling-only libSystem hooks out of the simulator libSystem's differently laid out `_libkernel_functions` (SIGBUS, 138). |
| **services** | the tool inherits the device's bootstrap port (darlingserver port donor, L3-0272: the device's DisplayHost), so it can look up what an app on that device can: the display server (QuartzCore), cfprefsd-style direct prefs, the bootstrap registry's daemons. |
| **parallel** | each exec is one more Darwin process on the device's darlingserver. `FROSTLINE_EXEC_SLOTS` (default 8) per device run at once; more wait for a free slot (bounded by `--timeout` when given). |
| **no device** | exit 125 with "no device is up: run `frostline up APP` ... or pass --up". `--up [APP]` starts one first (default Settings) and leaves it up for the next exec. |
| **--json / --report** | one JSON summary (exit, wall_s, tool_s, pid, donor, maps, Landlock outputs, diag file) as the last stderr line / into a file. The plain form prints nothing of exec's own on success. |
| **--tls-guard** | inserts the launch TLS guard apps get (`libFrostlineTLS19`); off by default because it prints a line on stderr and made no difference to the three probe tools (**M**). |

`--json`, `-v` and `-q` after `exec` belong to exec and the tool: the CLI's global-flag stripping does not touch them.

## Exec-host devices (canon4.25)

For tools that need a device kept up for hours (the build stream's storyboard and asset compilers), start one with
`frostline up --exec-host`:

```
frostline [--device tools1] up --exec-host [--idle 30m] [APP]     # Settings unless APP is named
frostline [--device tools1] exec -- /work/bin/tool ...            # as many calls as you like
frostline [--device tools1] status --json                         # exec_host: {idle_s, busy, idle_left_s}
frostline [--device tools1] down                                  # or let it end by itself
```

- **No session bound.** The device has a 24 h cap instead of the 10/23/60-minute bound (`--minutes` is ignored), so it no
  longer ends with "app bound reached" between builds.
- **Idle timeout.** It ends by itself after `--idle` (default 30 min; `90s`, `45m`, `2h`; 1 min to 24 h) with no exec call.
  Every exec restarts the clock when its tool starts and when it ends, and while any tool runs (an exec slot is held) the
  device never idles out. The supervisor ends it the way `down` does, and the session's `reason` says
  `exec-host idle for N s`.
- **Warm.** It is an ordinary device: the same darlingserver, bootstrap port donor and runtime view serve every call, so
  calls pay only the tool's own start.
- **App data.** An exec host's app is Settings; its data persists like any app's (`up --clear-state` erases it).

## How it works

1. The session (`frostline-agent/session.json`, or the `--device` one) names the device prefix and the launch record. exec
   takes from the launch's app environment only the runtime roots, the device identity (`SIMULATOR_*`), the home, the
   Darling launch keys (`__mldr_*`) and the admitted dyld shared cache (`DYLD_SHARED_CACHE_DIR`, private region), as
   launcher.c gives the app child. Nothing about the display, the UI observer, daemons or the app.
2. It adds `DARLING_DIAG_FILE` (L3-0271: libsystem_kernel's `__simple_printf`/`__simple_fprintf(1|2)` and mldr's
   own `stderr` write there instead of the tool's stdout/stderr) and `DARLING_BOOTSTRAP_DONOR_PID` = the device's
   DisplayHost (L3-0272: a process darlingserver sees with no Darling parent inherits that process's special and
   exception ports, as its child would; only the ports: no fork wait, no NOTE_FORK, no vchroot or groups).
3. It links the maps into the prefix, takes a slot, makes itself a child subreaper, applies Landlock in the child and
   `execve`s the kit's `mldr` with the host path of PROGRAM.
4. On exit or timeout it kills any descendants left (exact PIDs, reparented to it), unlinks the maps nobody else holds and
   keeps the Darling log only on failure.

Without L3-0272 a UIKit tool works but `+[CADisplay displays]` polls 5 s for a display server it cannot look up
(**M**: hello-uikit 5.35 s, label frame `{{179, 427}, {45, 21}}`); with it the tool reaches the device's display server
(1.1 s uncached, 0.49 s cached, frame `{{178.5, 427}, {45, 20.5}}`, the 3x scale of the device).

## Measured (lab 3, kit canon4.20 + core c48, iPhone 17 device with Settings up, dyld cache admitted)

| | wall (CLI) | tool (spawn to exit) |
|---|---|---|
| hello-c warm, median of 10 | 0.225 s | 0.088 s |
| hello-fnd warm, median of 10 | 0.318 s | 0.182 s |
| hello-uikit warm, median of 10 | 0.488 s | 0.353 s |
| hello-fnd / hello-uikit, first exec after `up` | 0.338 s / 0.541 s | 0.201 s / 0.405 s |
| cold: no device, page cache dropped, `exec --up settings` hello-c | 42.7 s | `up` 42.4 s + 0.089 s |
| 4 × hello-fnd at once / 8 × at once | 0.337 s / 0.475 s for all | 0.16-0.29 s each |
| 4 × hello-uikit at once | 0.532 s for all | |

The CLI's own cost is about 0.135 s (Python start, session read, Landlock). Leftover processes after every case: 0.

## Headless XCTest (logic bundles)

`frostline test --headless TARGET` runs a logic-test bundle (no host app) with Xcode's `xctest` agent from the XCTest
additions (`frostline setup --derive --xctest-platform DIR`), through exec on the up device. It reads the `.xctestrun`
(or takes a bare `.xctest`), substitutes `__TESTROOT__` and `__PLATFORMS__`, drops libRPAC as `frostline test` does,
maps the bundle's directory, and parses XCTest and Swift Testing result lines with `frostline_test.aggregate` into
JUnit. Exit 0 when every test passed. Hosted and UI-test bundles stay on `frostline test` (they need the app).

| bundle | result | wall |
|---|---|---|
| Ice Cubes `ModelsTests` (Swift Testing) | 7 / 7 passed | 1.33 s |
| Kickstarter `KsApiTests` (XCTest) | 345 / 345 passed | 2.43 s |
| Kickstarter `KDSTests` (snapshot tests) | 1 passed, 1 failed: "No reference was found on disk" (the snapshot references are not in the products) | 3.48 s |

## Installed kit: the service user (v50)

On an installed kit the CLI runs as the service user (`frostline`); the `frostline` command you type is a client that
hands each command over with `/usr/bin/sudo` (always that path: a build system may put a refusing `sudo` first on PATH,
MEASURED by the build stream). For `exec` the client, running as you:

1. copies each `--map` directory, a PROGRAM given as a host path, and the `--report` / `--diag` files into a private
   staging dir, `/var/tmp/frostline-exec-<your uid>/<random>/` (mode 0711 above it), which the service user can use;
2. runs the tool there with `--umask 000`, so everything it creates can be removed again;
3. applies what the tool did to your directories as you: new and changed files are written (yours, with your umask),
   files and directories it removed are removed, and the report and Darling log are copied to the paths you gave;
4. removes the staging dir (anything left with the tool's own restrictive modes is removed by the service user through
   `exec --cleanup`, which only takes a staging dir).

The exit status is the tool's; 125 with one line when staging or copying back fails.

The other commands that take your paths do the same (v50, ROOT addendum): `up --app PATH` / `up PATH.app`,
`relaunch --app PATH`, and `test TARGET [--xctestrun FILE]` (also `--headless`) copy a path the service user cannot
read (a check of the parent directories' and the path's "other" bits) into `/var/tmp/frostline-stage-<uid>/` first
and remove it when the command returns (`relaunch --app` keeps it for the running device; kept stages are pruned
after 6 h); `test --junit FILE` is written there and copied back to you. `add PATH` already streamed the app as you.
Run as the service user itself, `up --app` / `relaunch --app` now name the permission problem instead of
"no app at PATH" (`test` has said so since canon4.17, exec since v50). **M** (stand-in service user `nobody`,
caller home 750): add, `up --app`, `up PATH.app`, `relaunch --app`, `test --junit`, `test --headless --xctestrun
--junit` and `exec --map` all read the caller's private files and returned 0; both JUnit files came back owned by the
caller; no temporary stage was left (one `relaunch` stage kept, as designed). Costs: each map is copied in
both directions, so map the directories the job needs, not a whole tree. `{MAP}` works as on the lab route; host paths
inside ARGS are not rewritten (use `{MAPn}`).

**M** (lab 3, a stand-in service user `nobody`, the caller's home mode 750): the tool ran as uid 65534, read the
private input through the stage, its exit status 3 came back, its outputs (a new file, an appended file, a new 0755
subtree) arrived owned by the caller, a file it deleted was deleted, the report was copied back and nothing was left
in `/var/tmp/frostline-exec-1000`. Run directly as that user against the 750 home, exec now says
`--map /home/u/d: the nobody user that runs Frostline cannot enter /home/u (a mode-750 home?) ...` (exit 125) where
the build stream measured a PermissionError traceback, and the same for a PROGRAM there (was 127).

## Per-call cost and batching (v50)

Each exec starts one Darwin process: mldr, dyld (the device's shared cache when it is admitted), the frameworks the
tool links, then the tool. That start, not the tool's work, is most of a short job: the build stream measured
0.57 s inside the runtime and 0.79 s of wall per Core Data compile whose own work is about 6 ms (canon4.22.1, 4 vCPUs,
load about 10). A pre-started spawn path is not built (I: the dyld and framework start would have to be shared across
tools). Until then:

- give a tool many inputs per call (one call compiles a whole target's models or nibs), not one call per file;
- run at most as many execs at once as the machine has free CPUs: 4 parallel calls beat 8 on 4 vCPUs under load
  (build stream: 49.5 s vs 86.6 s for 144 jobs); `FROSTLINE_EXEC_SLOTS` caps it per device (default 8);
- keep the device up between calls (`exec --check` before a batch; `--up` only for the first).

## Parallel jobs (v50)

A build engine runs one exec per job, each with its own output directory, and lets exec name the guests:

```
frostline exec --map "$OUT" --map "$SRC" --map "$BIN" -- '{MAP2}/flmomc' '{MAP1}/Model.xcdatamodeld' '{MAP0}/Model.momd'
```

`$OUT` differs per job, so its guest name does too; `$SRC` and `$BIN` are the same for every job, so those guests are
shared (held shared, removed by the last user). Quote `{MAP…}` so the shell leaves it alone.

| (M, lab 3, kit canon4.22 + core c50g, iPhone 17 device with Settings up, no dyld cache yet, a cache build running) | result |
|---|---|
| 16 × `hello-c {MAP0}/h.txt 0` at once, each `--map OUT_i --map BIN`, `FROSTLINE_EXEC_SLOTS` 8 | 16/16 exit 0, 16 files, 16 distinct output guests, 1.92 s for all, longest slot wait 0.92 s |
| the same with 16 slots | 16/16, 1.94 s, longest slot wait 0.002 s |
| afterwards | 0 `fl-*` links, 0 lock files besides `maps.lock`, 0 tool processes |

## Darling diagnostics (L3-0281)

Darling's own lines (`darling: ...`, `Unimplemented syscall ...`) are never written through a process's live fd 1 or 2:

- `DARLING_DIAG_FILE` unset or empty (every app and daemon): a private copy of the stderr the process started with,
  taken before the program's own code runs, when that is a regular file (under Frostline the run's `stderr.log`, so
  `frostline logs`, the doctor and the fault counters see them as before); otherwise dropped. A program that
  `freopen`s or `dup2`s its stdout or stderr never receives them.
- `DARLING_DIAG_FILE=/path`: appended there (exec's per-run file); `-`: dropped.
- `DARLING_DIAG_FILE=stderr`: the debugging opt-in, everything on the live fd 2 (for an app:
  `FROSTLINE_CHILD_ENV_DARLING_DIAG_FILE=stderr`, I).

## Limits and notes

- An explicit GUEST name maps one host directory at a time per device; give parallel jobs `--map HOST` (exec names
  the guest) instead of numbering `/work1..N`.
- A tool that daemonizes is killed when it exits (its descendants are killed by PID).
- `frostline down` ends running execs with the device (their darlingserver goes away).
- Tools that need a real `UIApplication` (scenes, windows on screen) are apps: run them with `frostline up`.
- (v53) `fork`, `posix_spawn` and `execv` inside an exec'd tool work (see "child programs"); the children are the tool's descendants and are killed by PID with it.

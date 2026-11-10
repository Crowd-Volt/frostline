# frostline exec: headless tool mode

Lab 3 v48 (2026-11-10). **M** = MEASURED on lab 3, **I** = INFERRED.

`frostline exec` runs one simulator-runtime Mach-O to completion on a device that is already up: no DisplayHost of its
own, no install, no LaunchServices registration. stdin, stdout, stderr and the exit status are the tool's. It is the
runtime's generic way to run a command-line tool inside iOS 26.5 23F77 (a storyboard compiler, a Core Data model
compiler, an XCTest logic-test run), and nothing in it is specific to any one tool.

```
frostline exec [--device D] [--map HOST:/GUEST]... [--env K=V]... [--timeout S] [--cwd GUEST] [--up [APP]]
               [--json] [--report FILE] [--diag FILE] [--tls-guard] -- PROGRAM [ARGS...]

frostline test --headless TARGET [--target NAME] [--only Class[/method]]... [--junit FILE] [--timeout S] [--up [APP]] [--json]
```

## Contract

| | |
|---|---|
| **PROGRAM** | an arm64 simulator Mach-O: a mapped guest path (`/work/bin/tool`), a runtime path (`/usr/...`, `/System/...`, looked up in the device's runtime view), or a host path. Ad-hoc signed, unsigned or with a broken signature: all run, nothing checks the signature (**M**: a signed binary with one byte of `__cstring` changed runs). |
| **stdio** | the tool's own file descriptors, inherited: binary-safe, pipe-friendly, unbuffered by exec. Darling's and mldr's own diagnostics never reach them (L3-0271); they go to a per-run file under `STATE/tmp/frostline-exec/`, kept when the tool fails and named in the one stderr line exec then prints. |
| **exit status** | the tool's. 128+N when it died of signal N (one line on stderr says which). 124 after `--timeout` (the tool and every descendant are killed by exact PID). 125 = exec could not run it (no device up, bad `--map`, ...), with one line on stderr. 126 = PROGRAM is not an arm64 Mach-O. 127 = PROGRAM not found. |
| **--map HOST:/GUEST** | shows host directory HOST at `/GUEST` inside the device: a link in the device prefix (`PREFIX/GUEST -> /Volumes/SystemRoot/HOST`), removed when the last exec using it ends. GUEST is one top-level name. Concurrent execs share a GUEST only for the same HOST; another HOST on a busy GUEST is refused (exit 125, "use another guest name"). The first map is the working directory unless `--cwd` names another. |
| **writes** | Landlock (the launch's own write boundary, `arm-cpu-query/source_guard.py`): the tool may write the mapped directories, the device prefix (its tmp, home and caches) and `STATE/tmp`, nothing else. NoNewPrivs. Files land on the host owned by the invoking user. |
| **argv[0]** | the host form `/Volumes/SystemRoot/<host path>` (mldr opens a host path). Tools that locate resources from their own path work with it. |
| **services** | the tool inherits the device's bootstrap port (darlingserver port donor, L3-0272: the device's DisplayHost), so it can look up what an app on that device can: the display server (QuartzCore), cfprefsd-style direct prefs, the bootstrap registry's daemons. |
| **parallel** | each exec is one more Darwin process on the device's darlingserver. `FROSTLINE_EXEC_SLOTS` (default 8) per device run at once; more wait for a free slot (bounded by `--timeout` when given). |
| **no device** | exit 125 with "no device is up: run `frostline up APP` ... or pass --up". `--up [APP]` starts one first (default Settings) and leaves it up for the next exec. |
| **--json / --report** | one JSON summary (exit, wall_s, tool_s, pid, donor, maps, Landlock outputs, diag file) as the last stderr line / into a file. The plain form prints nothing of exec's own on success. |
| **--tls-guard** | inserts the launch TLS guard apps get (`libFrostlineTLS19`); off by default because it prints a line on stderr and made no difference to the three probe tools (**M**). |

`--json`, `-v` and `-q` after `exec` belong to exec and the tool: the CLI's global-flag stripping does not touch them.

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

## Limits and notes

- One GUEST name maps one host directory at a time per device; parallel jobs with different directories use different
  guest names (`/work1`, `/work2`) or one shared parent directory.
- A tool that daemonizes is killed when it exits (its descendants are killed by PID).
- `frostline down` ends running execs with the device (their darlingserver goes away).
- Tools that need a real `UIApplication` (scenes, windows on screen) are apps: run them with `frostline up`.

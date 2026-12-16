# Frostline JavaScript worker

The kit builds the Linux arm64 executable with Go 1.25.14 and checks its
SHA-256. Each execution starts a fresh worker in a transient systemd scope.
The scope independently enforces wall time, 1 GiB RAM, zero swap, 64 tasks and
one CPU worth of scheduling quota. A hard Linux CPU rlimit also caps the
worker's cumulative CPU time. `setpriv` sets no_new_privs and a parent-death
SIGKILL, and `env -i` leaves only the Go runtime limits in the environment.

The jail is the worker's own startup (`sandbox.go`), not an outer namespace
sandbox: it needs no user namespace, setuid helper or AppArmor profile. Before
it reads its first frame, the worker closes every inherited descriptor above
stderr except the Go runtime poller's own epoll and eventfd (listed from
/proc/self/fd with raw calls, closed with close_range, fatal on failure; package
initialization can start the poller, as wazero does on arm64), caps its core,
data, CPU and open-file limits, makes itself non-dumpable, and applies
no_new_privs, Landlock ABI 4 or newer (every right handled, no rule) and a
seccomp allowlist (default EPERM, measured with strace on the real worker) to
every thread. The jail code is covered by the
same SHA-256 pin as the rest of the worker, and the seccomp filter can refuse
exec outright because nothing is executed after it. Startup failures report
sandbox-unavailable. No path on the host is accessible in the worker. Its only
device channel is the inherited private broker socket.

Compiled QuickJS. The installer, as root, checks the worker against its pin and
runs it with an empty environment to compile QuickJS once into
`frostline-goru.cache` beside the worker (`frostline-goru cache DIR`, wazero's
compilation cache). It writes a sha256 pin of every cache file to
`frostline-goru.cache.sha256`. A run loads the cache before containment and
before it reads any input. It loads it only when root holds the cache alone: its
folder, every entry and the pin are root's and not group or world writable,
nothing in it is writable by the run, and every file matches the pin (`cache.go`,
SEC-3190). Otherwise, and on a miss, the run compiles in memory and writes nothing.

Tests: `FROSTLINE_GORU_TEST=1 bash build.sh OUT` runs the Go tests (the seccomp
policy table, each Landlock and privilege layer alone, and the escape probes).
`FROSTLINE_GORU_TEST_BINARY=PATH bash build.sh OUT` also writes the test binary;
`FROSTLINE_TEST_GORU_PROBE=PATH` then runs the escape suite in
`tests/test_goru_containment.py`: frostline run's own `run_script` starts that
binary as the worker (pin, service session, scope, prlimit, setpriv, env -i,
cwd), it runs the worker's real `main()` and `runOnce()`, and the probes in
`escape_test.go` attempt every escape once runOnce has contained it.

Bridge. goru runs every guest with its strict protocol: the host decoder ends
the run (`bridge-error`) at a malformed or unknown call before it is queued, so
the guest-side frame check in `lockdown.go` is a second layer, not the
authority.

Identity. The caller verifies the worker against the kit digest, holds the
verified executable open and executes that descriptor (`/proc/self/fd/N`). Each run
uses a fresh socket pair. The worker receives its end as stdin and sends the
bounded result on stdout.

Warm start. A worker reads two frames, both after containment. The first is the
prelude, which it evaluates at once, so a warm worker has QuickJS started and
the prelude parsed before its run is known (`main.go`). The prelude's last line
asks for the run: the lockdown's one-shot `__flBoot` sends the boot operation on
the raw bridge, and the worker then reads the boot frame (the script, its
language, the run's start, wall time and output cap). The run's wall time starts
there. The prelude evaluates the script by a direct eval in its own scope: the
lockdown keeps the real `eval` in its closure and installs a getter that removes
itself on its first read, which is that eval, so the script finds neither `eval`
nor `__flBoot`. The script is only text until then: no guest code runs before
the eval is taken. The guard on the boot is the worker's, not the frame check's
(which also refuses the boot operation from other code): the worker answers it
once, ends the run on a second call, and refuses every broker call before its
answer, since such a call would read the boot frame as its reply. The first
frame names the host's frame protocol (`protocol` in `main.go`): the worker
ships in the kit and the host in the CLI, and a worker of another protocol
refuses the run with a plain message instead of a guest error.

Guest surface. Before any guest code, the worker replaces QuickJS `std` with a
frozen bridge (`in.getline`, `err.puts`, `err.flush`), removes `os`, `bjson`,
`eval` (kept only for the one eval of the script, above) and the code-from-string constructors, refuses scripts that use
`import`, and turns any frame for an operation outside the allowlist (or a
malformed or split frame, or one with a key other than `id`, `fn` and `args`)
into a refused call that ends the run (the host's decoder folds key case, so a
key such as `FN` could otherwise carry another call). The check reads the
realm's intrinsics as they are, so a script that replaces one gets past it: the
host's strict decoder, the boot's one answer and the started gate are the
authority. `Error.prepareStackTrace` is fixed to undefined, so a script gets no
CallSites (whose `getFunction` would return the functions on the stack). A
failed or partial broker exchange ends the run as `bridge-error`.

QuickJS in wasm has no stack check, and this build lays its data out before its
64 KB stack. Recursion past the stack (about 200 nested calls) first overwrites
the interpreter's static memory; the run ends when that trips a trap, which can
come later or as another kind. The wasm and WASI boundary, the host's decoder
and one run per worker hold either way. Only an out-of-bounds trap is reported
as a `RangeError`, naming recursion as the likely cause. A QuickJS build linked
stack first would trap at once with nothing overwritten.

The worker closes the guest and broker when the script ends. The caller
tears down the scope on cancellation or timeout.

Use `frostline run - < script.js` or `frostline run script.js`.

The worker preflights TypeScript and strips types with the pinned, offline
esbuild transform inside the contained worker (no subprocess, no exec), limited to
300 ms; a transform that outlives that ends the run.
Use `frostline run script.ts` or supply `--lang ts` with
stdin or inline input. The transform does not type-check. QuickJS error
locations are mapped to the input source.

Code mode is on by default on every install. An administrator turns it off by writing `off` to `/etc/frostline/run` (`install.sh --no-code-mode` does).

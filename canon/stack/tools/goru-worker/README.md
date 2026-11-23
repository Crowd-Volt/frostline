# Frostline JavaScript worker

The kit builds the Linux arm64 executable with Go 1.25.5 and checks its
SHA-256. Each execution starts a fresh worker in a transient systemd scope.
The scope independently enforces wall time, 1 GiB RAM, zero swap, 64 tasks and
one CPU worth of scheduling quota. A hard Linux CPU rlimit also caps the
worker's cumulative CPU time. Bubblewrap provides private namespaces and a
read-only root containing only the pinned worker and its private procfs.

The worker applies Landlock ABI 4 or newer, no_new_privs and seccomp before
it reads the boot frame. Startup failures report sandbox-unavailable. No
code or operating-system directory from the caller is accessible in the
worker. Its only device channel is the inherited private broker socket.

Bridge. goru runs every guest with its strict protocol: the host decoder ends
the run (`bridge-error`) at a malformed or unknown call before it is queued, so
the guest-side frame check in `lockdown.go` is a second layer, not the
authority.

Identity. The caller verifies the worker against the kit digest, holds the
verified executable open and passes that descriptor to bubblewrap. Each run
uses a fresh socket pair. The worker receives its end as stdin and sends the
bounded result on stdout.

Guest surface. Before any guest code, the worker replaces QuickJS `std` with a
frozen bridge (`in.getline`, `err.puts`, `err.flush`), removes `os`, `bjson`,
`eval` and the code-from-string constructors, refuses scripts that use
`import`, and turns any frame for an operation outside the allowlist (or a
malformed or split frame) into a refused call that ends the run. A failed or
partial broker exchange ends the run as `bridge-error`.

The worker closes the guest and broker when the script ends. The caller
tears down the scope on cancellation or timeout.

Use `frostline run - < script.js` or `frostline run script.js`.

The worker preflights TypeScript and strips types with the pinned, offline
esbuild transform inside the contained worker (no subprocess, no exec), limited to
300 ms; a transform that outlives that ends the run.
Use `frostline run script.ts` or supply `--lang ts` with
stdin or inline input. The transform does not type-check. QuickJS error
locations are mapped to the input source.

On a team-layout install, an administrator enables code mode by writing `on goru` to `/etc/frostline/run`.

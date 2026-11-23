# Frostline JavaScript worker

The kit builds the Linux arm64 executable with Go 1.25.5 and checks its
SHA-256. The installed client starts a member worker in a transient systemd
scope. It compiles QuickJS once and instantiates a fresh guest per run.
The member admission lock allows one JavaScript run at a time.

Containment. The worker and its per-run connector contain themselves before
they read any input and exit if a step fails (no unconfined fallback):
no_new_privs; Landlock ABI 4 or newer (Linux 6.7+ with landlock in the boot
`lsm=` list; an older ABI refuses the engine) with every filesystem right
handled and no rule (no path can be opened, listed, written, truncated or
executed; TCP is handled; ABI 6 also scopes signals and abstract sockets);
seccomp with no new sockets, no connect, bind or listen, no exec, no new
processes (threads only), no file mode, owner, time, xattr or size changes, no
signals or process access to other processes, no namespaces or mounts, and
ENOSYS for system calls newer than the policy. Its environment is three fixed
Go variables and its descriptors are stdio on /dev/null, its socket and the Go
runtime's own.

Bridge. goru runs every guest with its strict protocol: the host decoder ends
the run (`bridge-error`) at a malformed or unknown call before it is queued, so
the guest-side frame check in `lockdown.go` is a second layer, not the
authority.

Identity. The client binds the endpoint in a verified private folder
(`$XDG_STATE_HOME/frostline/goru`, mode 700, no path component writable by
another account) and passes the bound socket, a one-shot key and a readiness
pipe; the worker listens, contains itself and reports readiness. The record
`goru-v1.id` (mode 600) names its pid, start time, kit digest and scope. Each
run authenticates both ends before any descriptor moves: the client checks
SO_PEERCRED (uid, pid, start time) and an HMAC proof of the key; the worker
checks the peer uid and the client's proof, and closes any descriptor sent
early. A worker of another build, or one that fails the handshake, is retired
by its scope; so is a worker after a run that ended uncertain (timeout,
cancellation, bridge failure), which also exits by itself.

Guest surface. Before any guest code, the worker replaces QuickJS `std` with a
frozen bridge (`in.getline`, `err.puts`, `err.flush`), removes `os`, `bjson`,
`eval` and the code-from-string constructors, refuses scripts that use
`import`, and turns any frame for an operation outside the allowlist (or a
malformed or split frame) into a refused call that ends the run. A failed or
partial broker exchange ends the run as `bridge-error`.

The per-run connector relays the bounded result and signals cancellation if
the caller exits. The worker closes the guest and broker after a run, exits
after one minute idle, and terminates if a cancelled guest fails to exit.

Use `frostline run --engine goru - < script.js`. Bubblewrap Python remains
the default for the deprecation release.

The worker preflights TypeScript and strips types with the pinned, offline
esbuild transform inside the contained worker (no subprocess, no exec), limited to
300 ms; a transform that outlives that ends the run and retires the worker.
Use `frostline run --engine goru script.ts` or supply `--lang ts` with
stdin or inline input. The transform does not type-check. QuickJS error
locations are mapped to the input source.

On a team-layout install the policy file `/etc/frostline/run` must say `on goru` (not only `on`) before `--engine goru` runs. A plain `on` enables the bubblewrap engine alone.

# Frostline Go style

## Types and errors

- Declare a distinct named type for every ID that crosses a package boundary, such as
  `type DeviceID string`, `RunID`, `LeaseID`, or `PlanID`. Convert strings and integers
  to the relevant type at the input boundary. Use the named type in parameters,
  results, struct fields, and map keys.
- Model closed unions as interfaces with an unexported marker method and a
  `//sumtype:decl` annotation. Cover every variant in a type switch. Cover every
  enum member in switches and transition maps. A default branch cannot satisfy
  exhaustiveness.
- Use sentinel errors or typed error structs. Match with `errors.Is` and `errors.As`.
  Preserve error identity with `%w` or `Unwrap` when adding operation context at an
  adapter boundary. Error text is for people.
- Give exported APIs concrete types or behavior-bearing interfaces. Reserve
  `any` and `interface{}` for the codec in `api/wire`.
- Put `context.Context` first on every I/O operation and pass the caller's
  context through. Use constructors and explicit startup for initialization.

## Dependencies

- `domain/` uses the standard library for pure computation. Pass clock readings
  and I/O results to the domain as data. The caller obtains them through ports.
- `ports/` can import the domain and use standard-library types in contracts.
  `ports/fake` can also import `ports` to implement those contracts.
- Adapters implement ports. They cannot import service or API packages.
  Command entry points compose adapters, service, and transports.
- Keep mutable state on explicit instances in service, adapters, and render.
  Use `panic` only in `main` or tests. Use `fmt.Print*` only in commands.

## Running the gate

Run `TMPDIR=/dev/shm python3 canon/ci/pr_check.py --runner check-pool`
for the full check. For Go-only iteration, run
`python3 canon/go/tools/check.py all`. The first run installs pinned tools
in the user cache. The gate checks lint, nil safety, imports, vet, and tests
with the race detector and shuffle enabled; that run also executes every fuzz
target's seed corpus as ordinary tests. It then fuzzes each target for a fixed
number of executions (`-fuzztime=Nx`, never wall time): 50,000 on a PR and
1,500,000 in the release check. A time budget made the gate flaky, because the
Go fuzz coordinator can report `context deadline exceeded` when the deadline
lands on a loaded box. `python3 canon/go/tools/check.py fuzz` is the long run
for a nightly (10,000,000 each); `FROSTLINE_FUZZ_EXECS=N` sets the count.
The targets of the Go modules beside this one are fuzzed with them.
The lint lane also lints the Go modules that have their own `go.mod`
(resident-worker, goru-worker, labctl, abtool) with this module's
`.golangci.yml`, whose rules scoped to them say why each differs;
`check.py modules` lints only those.

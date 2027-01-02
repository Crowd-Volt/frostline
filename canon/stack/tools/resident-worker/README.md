# frostline-resident: the per-device resident worker

The Python launch path does its work, then **execs this binary in place** (same PID) for the part of a device's life that is
only waiting. The PID, its parent and children, its fds (the device's LAUNCH.lock), cgroup, affinity and namespace do not
change, so `session.json`, `ps`, `down`, killrun and systemd see the same process. For a decision that writes the session
it runs a one-shot Python step; for the end of life it execs back into the same Python entry point (`--resume-fd`).

| Personality | Replaces (resident) | Python before it | Back to Python |
|---|---|---|---|
| `launch-worker` | launch.py's `worker.py` | the start of the shader compiler's service, whose child it stays; when that ends too early, this starts it again (`shaderservice.go`) | none |
| `supervise` | `frostline.py _supervise` loop (generic app) | one full loop iteration | steps: app-exit, boot, repair, repin, exec-idle, psave-control; exec back: stop, run.sh exit |
| `launch` | `frostline_launch.py supervise` and `tree`, from their first line on: asks the namespace service for the process, then is `launch-wait` (`serviceclient.go`) | none | in place, with the same arguments, for all that is not a plain start: a refusal, a wait in line, a service that is not there |
| `mount`, `view` | `frostline_mount.py` inside the account's namespace and `frostline_tree.py view`: one request each, not a wait | none | `mount`: in place, as above |
| `tree-identity` | the walk over the iOS runtime in `verdicts.py` `Store.tree_identity`, for the runner that goes on meanwhile: one answer, not a wait (`treeidentity.go`) | none | none: without an answer the runner walks itself |
| `launch-wait` | the wait of `frostline_launch.py supervise` and `tree`, the two stand-ins for the namespace service's processes | until the service has started the process | none |
| `host-wait` | the wait of `frostline_tree.py host`, the device's supervisor | until the runner has made its mounts and closed that channel | none; one `admit` step for each caller of the headless listener, which decides in Python who it is |
| `tree-wait` | the wait of `frostline_tree.py tree`, inside the device's namespaces | until the launch worker runs | none; one `handle-test` step for each request, as before |
| `dnssd-hold` | `serve.py` wait to the bound | to `ready.json` | exec back: bound or mdnsd exit |
| `msl-hold` | `flmslc.py serve`, the shader compiler's service | until it had no request for a minute | exec back: a request in the cache's `req/` |
| `runner` | the idle wait of an installed device's runner, `run.py` (`runner.go`) | until the app runs and nothing is in flight | exec back: every event, as a relaunch, a request to the time page or the end of the app |
| `monitor` | the frame monitor of one launch, `monitor.py` (`monitor.go`) | to the first UI frame | exec back: the end, a SIGTERM or a fault |
| `ns-hold` | the process that keeps an account's mount namespace alive, started by `frostline_nsd.py` (`nshold.go`) | none | none |
| `clock-hold` | `run.py` TimePage.WARDEN, beside each runner (a child, not an exec in place) | none (the Python part stays for a kit without this binary) | none |

At rest: `launch-worker`, `launch-wait`, `host-wait`, `tree-wait`, `dnssd-hold`, `msl-hold` and `clock-hold` do nothing for hours.
Their wait happens before the Go runtime starts (`rest.go`; the program's own entry point, `rest_arm64.s`): one thread and 12 KiB of
private memory instead of five to eight and 1.4 MiB. The first argument, `@r...`, says what to wait for; what comes starts the runtime
in the same process. One that was woken goes back to rest, by an exec of itself, once it was quiet for 10 s.

Handoff: a sealed memfd (`frostline-handoff`, all four seals) whose sha256 is in argv; refused otherwise (the worker then
goes back to Python with `event: stay`). Build: `build.sh OUT` (Go 1.25.14, standard library only, reproducible). No digest is
committed: every kit build runs `stack/kit/go-pins.sh` (two builds that must agree, the second with an empty Go cache from
a copy of the sources) and ships that digest as `frostline-resident.sha256`.
Tests: `go test ./...` here and `canon/stack/tools/tests/test_resident_worker.py`.

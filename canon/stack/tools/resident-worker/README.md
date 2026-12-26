# frostline-resident: the per-device resident worker

The Python launch path does its work, then **execs this binary in place** (same PID) for the part of a device's life that is
only waiting. The PID, its parent and children, its fds (the device's LAUNCH.lock), cgroup, affinity and namespace do not
change, so `session.json`, `ps`, `down`, killrun and systemd see the same process. For a decision that writes the session
it runs a one-shot Python step; for the end of life it execs back into the same Python entry point (`--resume-fd`).

| Personality | Replaces (resident) | Python before it | Back to Python |
|---|---|---|---|
| `launch-worker` | launch.py's `worker.py` | the start of the shader compiler's service, whose child it stays | none |
| `supervise` | `frostline.py _supervise` loop (generic app) | one full loop iteration | steps: app-exit, boot, repair, repin, exec-idle, psave-control; exec back: stop, run.sh exit |
| `dnssd-hold` | `serve.py` wait to the bound | to `ready.json` | exec back: bound or mdnsd exit |
| `msl-hold` | `flmslc.py serve`, the shader compiler's service | until it had no request for a minute | exec back: a request in the cache's `req/` |
| `clock-hold` | `run.py` TimePage.WARDEN, beside each runner (a child, not an exec in place) | none (the Python part stays for a kit without this binary) | none |

Handoff: a sealed memfd (`frostline-handoff`, all four seals) whose sha256 is in argv; refused otherwise (the worker then
goes back to Python with `event: stay`). Build: `build.sh OUT` (Go 1.25.14, standard library only, reproducible). No digest is
committed: every kit build runs `stack/kit/go-pins.sh` (two builds that must agree, the second with an empty Go cache from
a copy of the sources) and ships that digest as `frostline-resident.sha256`.
Tests: `go test ./...` here and `canon/stack/tools/tests/test_resident_worker.py`.

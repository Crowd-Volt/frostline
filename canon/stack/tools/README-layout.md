# Frostline CLI layout

The installed command is the Go front, [canon/go/cmd/frostline](../../go/cmd/frostline). It answers what belongs to the
caller's machine itself and sends device verbs to the core, [canon/go/cmd/frostline-core](../../go/cmd/frostline-core).
The core answers them in Go or runs the Python service for a step. What has no route to the core the front hands to the
Python client: bare `frostline help` and `help TOPIC`, `run`, `artifacts`, `gc`, `setup`, `device trust` and `device untrust`.

[verbs.json](verbs.json) is the one catalog of operations. The `impl` of each says who answers it: `go`, `python` or `front`
([notes](verbs/README.md)). Edit it when the command surface changes, keep the Python parser equal to its `args`, and run the
generators.

## The Go side

| Part | What it has |
| --- | --- |
| [cmd/frostline](../../go/cmd/frostline), [cli](../../go/cli) | the front, its grammar and its client workflows, as `compare` |
| [service](../../go/service) | dispatch, admission and authorization |
| [service/verbs](../../go/service/verbs) | the native handlers: input, lifecycle, observe |

## The Python side

| File | What it has |
| --- | --- |
| [frostline_client.py](frostline_client.py) | the entry point of the caller's side; the code is in [frostline_client_main.py](frostline_client_main.py) |
| [frostline.py](frostline.py) | the entry point of the service's side; it starts [frostline_core.py](frostline_core.py), which has session state and shared device operations |
| [frostline_parser.py](frostline_parser.py) | argparse and public help |
| [registry.py](frostline_commands/registry.py), [schema.py](frostline_commands/schema.py) | the typed commands, their arguments and routes. A command marked `served_by_core` or `core_only` has only its grammar here |
| [host.py](frostline_commands/host.py) | the shared service operations that the handlers get |
| [up.py](frostline_commands/up.py), [up_plan.py](frostline_commands/up_plan.py), [up_effects.py](frostline_commands/up_effects.py) | `up`: its arguments, its launch decisions, and the start of the session |
| [flows.py](frostline_commands/flows.py) | `flow` and `run`; [frostline_core.py](frostline_core.py) plays Maestro flows |

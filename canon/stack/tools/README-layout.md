# Frostline CLI layout

The installed command enters through [frostline_client.py](frostline_client.py).
[frostline_client_main.py](frostline_client_main.py) handles caller-owned work
and hands device operations to the service. [frostline.py](frostline.py) starts
[frostline_core.py](frostline_core.py), which owns service dispatch, admission,
session state, and shared device operations.
[frostline_parser.py](frostline_parser.py) assembles argparse and renders public
help.

## Core verbs

| Verbs | Implementation |
| --- | --- |
| `up` | [up.py](frostline_commands/up.py) declares arguments, [up_plan.py](frostline_commands/up_plan.py) makes launch decisions, and [up_effects.py](frostline_commands/up_effects.py) reserves the device and brings up the session. |
| `status`, `apps`, `ps`, `devices`, `doctor`, `gc` | [status.py](frostline_commands/status.py) reads one session. [host_reads.py](frostline_commands/host_reads.py) reads inventories, diagnostics, and cleanup plans. |
| `add`, `remove`, `data`, `relaunch`, `down`, `test` | [lifecycle.py](frostline_commands/lifecycle.py) owns app, data, and device lifecycle handlers. |
| `look`, `ui-tree`, `screenshot`, `stats` | [observation.py](frostline_commands/observation.py) owns observation and the internal `_shot` and `_evidence` routes. |
| `tap`, `tap-label`, `swipe`, `pinch`, `rotate`, `type`, `key`, `back` | [tap.py](frostline_commands/tap.py) owns coordinate and reference taps. [input.py](frostline_commands/input.py) owns the other input handlers. |
| `wait`, `wait-for`, `wait-stable`, `expect`, `logs` | [conditions.py](frostline_commands/conditions.py) owns waits and assertions. [logs.py](frostline_commands/logs.py) owns log reads. |
| `record`, `motion`, `take`, `frame` | [capture.py](frostline_commands/capture.py) owns recording and motion. [frostline_frame.py](frostline_frame.py) owns `take` and frame stepping. |
| `flow`, `run` | [flows.py](frostline_commands/flows.py) owns declarations and handlers. [frostline_core.py](frostline_core.py) executes Maestro flows. [frostline_client_main.py](frostline_client_main.py) handles caller-side staging and code-mode run admission. |
| `compare` | The Go front runs it as a client workflow: [compare.go](../../go/cmd/frostline/compare.go) and [cli/compare](../../go/cli/compare). |

The [registry](frostline_commands/registry.py) collects typed commands.
[Schema declarations](frostline_commands/schema.py) define their arguments
and route metadata. The [host adapter](frostline_commands/host.py) supplies
shared service operations to those handlers. Update the declaration or
[manifest template](verbs.template.json) when the command surface changes,
then run [generate_cli_reference.py](generate_cli_reference.py) to refresh
[verbs.json](verbs.json).

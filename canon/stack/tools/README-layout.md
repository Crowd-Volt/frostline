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
| `tap`, `tap-label`, `double-tap`, `swipe`, `hold`, `pinch`, `rotate`, `type`, `key`, `back` | [tap.py](frostline_commands/tap.py) owns coordinate and reference taps. [input.py](frostline_commands/input.py) owns the other input handlers. |
| `wait`, `wait-for`, `wait-stable`, `wait-home`, `expect`, `logs` | [conditions.py](frostline_commands/conditions.py) owns waits and assertions. [logs.py](frostline_commands/logs.py) owns log reads. |
| `record`, `motion`, `view`, `take`, `frame`, `capture`, `strip` | [capture.py](frostline_commands/capture.py) owns recording, motion, and viewer launch. The viewer has its own parser in [frostline_view.py](frostline_view.py). [frostline_frame.py](frostline_frame.py) owns `take` and frame stepping. [frostline_core.py](frostline_core.py) runs `capture` and `strip`. |
| `flow`, `do`, `run` | [flows.py](frostline_commands/flows.py) owns declarations and handlers. [frostline_core.py](frostline_core.py) executes Maestro flows. [frostline_client_main.py](frostline_client_main.py) handles caller-side staging and code-mode run admission. |
| `compare`, `dev`, `project`, `session`, `use`, `explore` | [workflows.py](../extensions/workflows.py) and [explore_workflow.py](../extensions/explore_workflow.py) run in the calling account. Saved-crawl reads and `restart-app` remain in [frostline_core.py](frostline_core.py). |

The [registry](frostline_commands/registry.py) collects typed commands.
[Schema declarations](frostline_commands/schema.py) define their arguments
and route metadata. The [host adapter](frostline_commands/host.py) supplies
shared service operations to those handlers. Update the declaration or
[manifest template](verbs.template.json) when the command surface changes,
then run [generate_cli_reference.py](generate_cli_reference.py) to refresh
[verbs.json](verbs.json).

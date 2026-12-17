# The verb catalog

`../verbs.json` is the one catalog, written by hand. It has one `operations` map keyed by path (`tap`, `state push`,
`device open-url`, `_runtime`). Nothing else names an operation: the Go grammar, `fl.d.ts`, the `execute` description,
`search`, the Code Mode methods, the three hint tables, `core-dispatch.json` and the skill's example line are generated from it
(`regen`: see below). `tests/test_one_name.py` fails on a second name or a hand-kept mapping.

## An operation

| field | meaning |
|---|---|
| `exposure` | `core` (inline in `execute`, `d.<name>`), `namespace` (`d.<ns>.<leaf>`, found by `search`) or `cli-only` (never in Code Mode) |
| `site` | `box` runs on the box; `caller` runs on the machine the agent runs on (`net forward`, `rn`, `login`, ...) |
| `impl` | `go` (a `service.Native` handler), `python` (the Python CLI answers it) or `front` (the Go front: it has no grammar here) |
| `parser`, `json`, `human`, `kit`, `skill`, `policy`, `core_role`, `path_verb`, `errors`, `cli_only`, `not_in_skill` | the binding and manifest of the handler; `test_verb_manifest.py` re-derives them from the code and requires them to match |
| `guard` | `serve_scope`, `device_gate`, `shared_box`, `screen`, `stdin`, `default_deadline_s`, pinned flags and values, `admin_flags`, `writes` |
| `core_route` | `public` for an operation the front routes to the core (`core-dispatch.json`) |
| `args`, `cli` | the argparse grammar (`args` is its argument list, `cli` its prog, epilog, groups, mutex): the Python parser of every operation that has one must equal it (`tests/test_verb_grammar.py`) |
| `agent` | the Code Mode method: `path` (the CLI path in camelCase), `doc`, `keywords`, `args` (the TypeScript types), `overloads`, `reply`, `leading`, and the broker's binding (`route`, `custom`, `direct`, `positionals`, `options`). An `options` flag `!NAME` sends the negated boolean; `!NAME=TOKEN` sends `--NAME TOKEN` for `false` and nothing for `true` (only `up`'s `park`: `--variant nopark`, the one option that reaches a CLI-only flag) |
| `routes` | the broker's JSON-step route table entries of this operation (argument kinds, scope, admin and write flags). A route that names no `scope` takes `guard.serve_scope` |
| `examples` | the first example line is the skill's |
| `authz` | `reads` (`open`, `device`, `resolved`), `diagnostic`, `carries_previous`, `stops_settle`: the authz and settle sets, generated into `schema.VerbRole` |
| `guesses`, `flag_guesses` | the words people type for it: `{words, cli}` feeds the CLI verb hints (`root.verb_hints`, `frostline_cliux.VERB_HINTS`), `{words, call}` the script prelude's `MEANT`; `flag_guesses` the flag hints |

Top level: `root` (the root grammar), `root_extra_verbs`, `uncatalogued` (parsers that are no verb), `flag_guesses_any`, `env_keep`,
`code_mode` (conventions, namespaces, types, replies, reducers, check files, and `caller_tools`: the description, keywords, actions and option
schemas of the MCP tools `net` and `rn` that run the `site: caller` operations on the agent's machine; each action is an operation `<tool> <action>`),
`code_mode_worker`. Also generated from the operations: `authz` (the read sets, diagnostic, carries-previous and stops-settle flags) becomes `schema.VerbRole`.

## Changing the surface

1. Edit `verbs.json`: add or change the operation. Write the guard in the same entry.
2. Keep the Python parser (if the operation has one) equal to `args`/`cli`.
3. Run `canon/stack/tools/generate_cli_reference.py`, then from `canon/go` `go run ./cmd/schemagen` and `go test ./codemode ./cli/frontdocs -run 'TypesFile|CheckTypes|ReferenceFile' -update` (they write `fl.d.ts`, `fl.check.d.ts` and `docs/reference/`). A Code Mode method needs at least one example in its `agent` block (`examples`, script lines); `TestEveryCatalogExamplePasses` type-checks them.
4. Run `test_verb_grammar`, `test_one_name`, `test_cli_command_registry` and `canon/valtools/common/tests/test_verb_manifest.py`.

## Core roles

`core_role` is hand-written, and it is the only place the core's own machinery is declared:

- `"step"`: a step the core runs itself for one of its verbs (`_runtime`, `_test-step`, `_warm-app`, `_record-capture`). No caller may
  name it, whoever they are: the service answers it as an unknown command and the CLI refuses a process the core did not start.
- `"store"`: the core's own session store (`_session`), which gets a lane of its own.

Everything else the authorization rules need is declared: `guard.device_gate` (`exempt` names no device's session) and
`guard.shared_box` (`runtime/admin` is hidden from members; an underscore verb with `member` is one a member's client may type).
`schemagen` turns them into `schema.VerbRole`.

## Verbs the Go front handles

A verb the Go front (`canon/go/cmd/frostline`) handles is a `FRONT` row of `test_verb_manifest.py` (handler `go:cmd/frostline/<file>.go:<func>`,
kit `["frostline-front"]`). A front command with no grammar in the catalog is an operation with `impl: front`. Shipped extensions are
not catalog rows: the front runs `libexec/frostline/frostline-NAME` with a public `NAME.ext.json` itself.

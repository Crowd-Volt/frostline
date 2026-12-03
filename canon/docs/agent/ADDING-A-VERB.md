# Add a Frostline verb

- Add the operation to [verbs.json](../../stack/tools/verbs.json) (`operations`, keyed by its path): exposure, site, impl, the guard (device-owner and shared-box rules, stdin, deadline, scope), the grammar (`args`, `cli`), and for a Code Mode method the `agent` block (doc, typed args, reply). One path: the Code Mode path is the CLI path. Never add an alias, and never write a verb name in a table elsewhere.
- Register the Python parser and its handler when Python answers it; its subparser name is the path, and its arguments must equal `args` (`test_verb_grammar`). Check where `--json` is parsed and which function renders human output.
- Add its implementation modules to `make_kit412.py` so the installed kit can load them.
- Run the generators (`generate_cli_reference.py`, `generate_fl_types.py`, `go run ./cmd/schemagen` in `canon/go`): they write `fl.d.ts`, the Go catalog, the Code Mode contract, `core-dispatch.json` and the skill's example line.
- Classify the public verb in `contract_suite.POLICY`. Review `SAFE_ACTIONS`, `DENY_FLAGS`, and `LIVE_CAP` when generated cases could mutate state or need a live device. Add a focused case when the generated samples miss a distinct workflow.
- Add a `SKILL.md` reference if agents need it in the quickstart. Keep the file at or below 12,000 bytes. Otherwise record why the quickstart omits it.
- Run `python3 canon/ci/pr_check.py --suite canon/valtools/common --only test_verb_manifest` and `--suite canon/stack/tools --only test_one_name --only test_verb_grammar`. For positional commands with handwritten dispatch or a separate parser, register the route in [the check](../../valtools/common/tests/test_verb_manifest.py) too. See [the catalog notes](../../stack/tools/verbs/README.md).

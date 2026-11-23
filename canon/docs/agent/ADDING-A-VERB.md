# Add a Frostline verb

- Register the CLI parser and each action that has its own behavior. Check where `--json` is parsed and which function renders human output.
- Declare the code-mode route in `verbs.json` with typed argument kinds, a required scope and a bounded result. Regenerate `fl.d.ts`. Record the reason for laptop-only or service-only routes.
- Review the device-owner and shared-box checks, control lease, stdin handling, and deadline. Check the installed client too if it handles the verb directly.
- Add its implementation modules to `make_kit412.py` so the installed kit can load them.
- Classify the public verb in `contract_suite.POLICY`. Review `SAFE_ACTIONS`, `DENY_FLAGS`, and `LIVE_CAP` when generated cases could mutate state or need a live device. Add a focused case when the generated samples miss a distinct workflow.
- Add a `SKILL.md` reference if agents need it in the quickstart. Keep the file at or below 12,000 bytes. Otherwise record why the quickstart omits it.
- Update [verbs.json](../../stack/tools/verbs.json) and run `python3 canon/ci/pr_check.py --suite canon/valtools/common --only test_verb_manifest`. The full `pr_check` includes this suite. For positional commands with handwritten dispatch or a separate parser, register the route in [the check](../../valtools/common/tests/test_verb_manifest.py) too.

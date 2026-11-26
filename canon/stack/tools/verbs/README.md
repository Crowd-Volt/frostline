# Verb sources

Each `verbs/<verb>.json` describes one verb: its argparse grammar (exported by `export_grammar.py`), whether the core
dispatches it natively (`impl`), and its **manifest**: the parser, JSON mode, human renderer, MCP tools, guard and the
kit files that implement it. `generate_cli_reference.py` assembles `../verbs.json` from these files, and `schemagen`
turns them into the Go catalog (`canon/go/schema/catalog_gen.go`). `valtools/common/tests/test_verb_manifest.py`
re-derives every manifest from the code and requires the files to match.

## Verbs the Go front handles (ruling 34)

When a verb moves into the Go front (`canon/go/cmd/frostline`), its paths go in the `FRONT` table of
`test_verb_manifest.py`, not in `MANUAL`, `CALLER` or `DELEGATES`:

```python
FRONT = {
    'mcp': ('go:cmd/frostline/mcp.go:routeMCP', 'protocol'),
    'mcp call': ('go:cmd/frostline/mcp.go:mcpCall', 'protocol'),
    ...
}
```

- **Handler.** `go:cmd/frostline/<file>.go:<func>`, recorded as both `parser` and `human`. The test checks that the
  path is under `cmd/frostline/` and that the file declares that function or method.
- **Kit.** `["frostline-front"]`: the front binary the kit builds, pins and ships (`put_front` in `make_kit412.py`).
  No Python module is listed, because none runs.
- **MCP.** The per-verb tool mapping comes from `MCP_TOOLS` (the tools the Go front serves), checked against the
  recorded list in `canon/go/cli/codemode/testdata/mcp-tools.json`.
- **`impl` is unchanged.** It still says whether the core dispatches the verb natively; a FRONT verb the core never
  receives keeps `legacy`.
- **Guard and policy.** Derived as for any verb: the core still enforces ownership and admission for every call the
  front makes.

**Shipped extensions are not FRONT rows.** The front runs every public extension the kit ships
(`libexec/frostline/frostline-NAME` with a public `NAME.ext.json`) itself, for every allowed origin: a team member gets
the shipped ones only, with a fixed `PATH` and the installed wrapper as `FROSTLINE_BIN`, and a gated origin gets exit 2.
The kit's manifests are that table, so extensions stay out of the catalog (and framework names out of core sources,
`test_rn_core_boundary.py`).

Every W2 cutover that moves a verb into the front (run, tap, observe, input) adds its paths here in the same PR that
deletes the Python handler, then regenerates the verb files and `verbs.json`.

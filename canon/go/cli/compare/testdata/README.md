# Parity fixtures

`parity/*/` were recorded from the Python `frostline_compare.py` (canon main 8f8814d56, before it was deleted) on scripted passes:
`inputs.json` is what the three passes observed, `scenario.json` the verb replies and the options, and `expected.json` what the
Python produced: exit code, `result.json`, `report.md`, the files it left (pictures by decoded-pixel hash) and the calls it made.
`parse.json` is the Python option parser on the same words. `TestParityWithThePythonCompare` and `TestParseMatchesThePythonParser`
hold the Go compare to them. Paths, timings and picture byte sizes (zlib output) are normalised out; nothing else is. One text is no
longer the Python's: the next step of a failed flow is a command alone, and its words are the hint.

`record_parity.py` is the recorder: it regenerates every directory here from the Python compare at canon 8f8814d56 (the recipe is in its
docstring). Besides the relative `--out out` scenarios it records an absolute `--out` and flows that bring a `.maestro` tree; the Go test
also checks, on each `flow` call, that the staged flow and tree files exist and can be read by other users.

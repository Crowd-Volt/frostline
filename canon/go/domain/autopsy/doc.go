// Package autopsy is the analysis behind `frostline autopsy`: what killed a retained run. It reads the files of a run folder (logs,
// crash reports, traces, maps, the session record, a UI tree, the frames), through a Folder the adapter implements, and answers one
// bounded, redacted object: a verdict (crash, abort, hang, resource limit, OOM, daemon loop, exit), the stack that died, the
// anomalies before it and the layer to look at.
//
// It is frostline_autopsy.py's engine in Go: the same answers on the recorded corpus of testdata/cases, whose goldens the Python
// engine wrote before it was removed (testdata/gen). The answer is built the way the Python built it, as ordered objects, because its
// shape is the contract: key order, which keys a branch writes and what a value shows when a session record held something odd.
package autopsy

// Package report builds the bug bundle `frostline report` writes: the pieces a run leaves, scrubbed, laid out under one folder
// named for the run, audited so that no secret value or shape is left, and packed into one .tar.gz that stays under a size cap. It
// is frostline_report.build_report: the layout, the tails of the logs, the rows of the call record, the secure ui-tree fields and
// the audit are the same; where the host is read, which run is meant and who may read it are not its business.
package report

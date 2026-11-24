//go:build race

package sqlite_test

// raceEnabled skips latency thresholds: the race detector slows every memory access several fold.
const raceEnabled = true

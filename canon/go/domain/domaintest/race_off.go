//go:build !race

package domaintest

// raceDetector is true in a binary built with -race.
const raceDetector = false

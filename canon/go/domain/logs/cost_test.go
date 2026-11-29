package logs

import (
	"strings"
	"testing"
	"time"
)

// B4: a log of nothing but BEGIN lines and words costs a read no more than its length, however many lines are asked for.
func TestManyBeginLinesCostTheirLength(t *testing.T) { // not parallel: it measures time
	if raceDetector {
		t.Skip("the race detector makes a regular expression ten times slower: the time says nothing")
	}
	log := memFile(strings.Repeat("a b\n-----BEGIN PRIVATE KEY-----\n", 200_000))
	for name, read := range map[string]func() error{
		"live": func() error { _, err := ReadLive(log, log.Size(), &Live{Tail: 1_000_000, Level: -1}); return err },
		"run":  func() error { _, err := ReadRun(log, &RunRead{Tail: 1_000_000}); return err },
		"head": func() error { _, err := ReadRun(log, &RunRead{Head: 1_000_000}); return err },
	} {
		started := time.Now() //nolint:forbidigo // a test of how long a call takes
		if err := read(); err != nil {
			t.Fatal(err)
		}
		if took := time.Since(started); took > 8*time.Second {
			t.Errorf("%s: %v", name, took)
		}
		t.Log(name, time.Since(started))
	}
}

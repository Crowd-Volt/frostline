package rn

import (
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// A box says of a phone that has ended: session null, its name under last. The `down` before this `rn up` wished for a spare, and the wish is
// called off by that name.
func TestRnUpCallsOffTheSpareOfAnEndedSessionThatStandsUnderLast(t *testing.T) {
	box := newFakeBox(t, false)
	box.behindContext()
	writeFile(t, filepath.Join(box.dir, "status"), `{"ok":true,"supervisor_alive":false,"state":"ended","session":null,"free":true,"last":{"session":"s-old","state":"ended"}}`)
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
	if code != 0 || !ok(result) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	box.run(t, "down")
	if log := readAll(filepath.Join(box.dir, "down.log")); !strings.Contains(log, "down --only-unclaimed --no-refill --session s-old --json\n") {
		t.Errorf("the spare it wished for was not called off: %q", log)
	}
}

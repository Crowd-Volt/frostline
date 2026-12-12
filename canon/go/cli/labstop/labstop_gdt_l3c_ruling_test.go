//go:build linux && rootruling

package labstop

import "testing"

// RULING L3c-N1: `--timeout NaN` passes the entry's check (NaN <= 0 is false and NaN is not Inf), so the stop runs with a
// deadline from an undefined float-to-duration conversion; it should be a usage refusal (exit 2) like 0 and negative words.
func TestTheEntryRefusesATimeoutThatIsNotANumber(t *testing.T) {
	coreAt(t, nil)
	code, answer, _, _ := run(t, "--state", "/s", "--runs", "/r", "--timeout", "NaN")
	if code != 2 || answer["error"] != "usage" {
		t.Fatalf("NaN timeout: %d %v", code, answer)
	}
}

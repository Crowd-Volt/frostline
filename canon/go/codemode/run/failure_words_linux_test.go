//go:build linux

package run

import (
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// The words of a plain d.expect that was not met reach the script whatever spaces the labels have, and however long the screen is.
func TestAVerbsWordsAreNotLostForASpaceOrTheirLength(t *testing.T) {
	long := "expected 'Sent', the screen has nothing like it. Screen shows: 9:41\u202fPM | " + strings.Repeat("Apple\u00a0Account | ", 30)
	got := failureMessage("expect", "expectation", runjson.Object{"message": long})
	if want := "expected 'Sent', the screen has nothing like it. Screen shows: 9:41 PM | " + strings.Repeat("Apple Account | ", 30); got != want {
		t.Errorf("%d: %q", len(got), got)
	}
	if got = failureMessage("expect", "expectation", runjson.Object{"message": "a\x1b[31m"}); got != "expect failed (expectation)" {
		t.Errorf("a control character: %q", got)
	}
}

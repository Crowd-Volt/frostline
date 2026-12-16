package typing

import (
	"context"
	"testing"
	"time"
)

// codeField is a 4-digit code field that submits on its last digit: each key shows 30 ms after it went out, and the sheet
// closes (the field cannot be read) leaveAfter after the last digit shows, or never when leaveAfter is 0.
type codeField struct {
	text       string
	shownAt    []time.Duration
	now        time.Duration
	leaveAfter time.Duration
	keep       int // characters the field keeps (a field that drops the rest)
}

func (f *codeField) Key(context.Context, int) error {
	f.shownAt = append(f.shownAt, f.now+30*time.Millisecond)
	return nil
}

func (f *codeField) Backspace(context.Context) error { return nil }
func (f *codeField) CaretEnd(context.Context) bool   { return false }
func (f *codeField) Starved() bool                   { return false }
func (f *codeField) Now() time.Time                  { return time.Unix(1_000_000, 0).Add(f.now) }
func (f *codeField) Sleep(_ context.Context, d time.Duration) {
	f.now += d
}

func (f *codeField) Read(context.Context) (string, bool) {
	f.now += 8 * time.Millisecond
	shown := 0
	for _, at := range f.shownAt {
		if at <= f.now {
			shown++
		}
	}
	shown = min(shown, f.keep)
	if f.leaveAfter != 0 && len(f.shownAt) == len(f.text) && shown == f.keep && f.now >= f.shownAt[len(f.shownAt)-1]+f.leaveAfter {
		return "", false
	}
	return f.text[:shown], true
}

// cv-switch 12-16: a code field that submits on its last digit closed its sheet 70-80 ms after the echo, inside the 200 ms still
// window, and the fill failed "unreadable" with the code on screen. The field was seen holding the whole text: it is done.
func TestAFieldThatTakesTheWholeTextAndLeavesIsDone(t *testing.T) {
	f := &codeField{text: "1111", leaveAfter: 70 * time.Millisecond, keep: 4}
	got, err := RunAck(t.Context(), f, "", "1111")
	if err != nil {
		t.Fatal(err)
	}
	if !got.OK || !got.LeftFocus || got.Reason != "" || got.Typed != 4 || got.Value == nil || *got.Value != "1111" {
		t.Fatalf("got %+v", got)
	}
}

// A field that leaves before it shows the whole text has not taken it.
func TestAFieldThatLeavesShortOfTheTextStillFails(t *testing.T) {
	f := &codeField{text: "1111", leaveAfter: 70 * time.Millisecond, keep: 3}
	got, err := RunAck(t.Context(), f, "", "1111")
	if err != nil {
		t.Fatal(err)
	}
	if got.OK || got.LeftFocus || got.Reason == "" {
		t.Fatalf("got %+v", got)
	}
}

// A field that stays settles as before: done, and it never left.
func TestAFieldThatStaysIsDoneWithoutLeaving(t *testing.T) {
	f := &codeField{text: "1111", keep: 4}
	got, err := RunAck(t.Context(), f, "", "1111")
	if err != nil {
		t.Fatal(err)
	}
	if !got.OK || got.LeftFocus {
		t.Fatalf("got %+v", got)
	}
}

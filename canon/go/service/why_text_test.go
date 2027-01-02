package service

import "testing"

// A refusal that says why prints its Next line only when it has a way on: an empty "Next:" reads as a missing instruction.
func TestWhyTextPrintsNextOnlyWhenSet(t *testing.T) {
	f := Fail(ClassUsage, "x")
	f.Why = "Because."
	if got, want := whyText("x refused", f), "frostline: x refused\n  Because.\n"; got != want {
		t.Errorf("without Next: %q, want %q", got, want)
	}
	f.Next = "frostline status"
	if got, want := whyText("x refused", f), "frostline: x refused\n  Because.\n  Next:  frostline status\n"; got != want {
		t.Errorf("with Next: %q, want %q", got, want)
	}
	f.Why = ""
	if got, want := whyText("x refused", f), "frostline: x refused\n  Next:  frostline status\n"; got != want {
		t.Errorf("without Why: %q, want %q", got, want)
	}
}

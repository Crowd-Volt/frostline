package coderun

import (
	"context"
	"slices"
	"testing"
)

func TestRunWordsReadsWhatExecuteSends(t *testing.T) {
	for _, c := range []struct {
		device *string
		argv   []string
		words  []string
		isRun  bool
	}{
		{argv: []string{"--json", "run", "-", "--lang", "js", "--mcp-images"}, words: []string{"-", "--lang", "js", "--mcp-images"}, isRun: true},
		{argv: []string{"--json", "--device", "sim-9", "run", "-"}, device: named("sim-9"), words: []string{"-"}, isRun: true},
		{argv: []string{"--json", "--device", "run", "run"}, device: named("run"), words: []string{}, isRun: true}, // "run" names the device
		{argv: []string{"--json", "run"}, words: []string{}, isRun: true},
		{argv: []string{"run", "-"}},                            // no --json: not execute's words
		{argv: []string{"--json", "look"}},                      // another verb
		{argv: []string{"--json", "--device", "sim-9"}},         // no verb
		{argv: []string{"--json", "--device", "sim-9", "look"}}, // another verb on a device
		{argv: []string{"--json"}},
		{argv: nil},
	} {
		device, words, isRun := runWords(c.argv)
		if isRun != c.isRun || !slices.Equal(words, c.words) || (device == nil) != (c.device == nil) ||
			(device != nil && *device != *c.device) {
			t.Errorf("runWords(%q) = %v %q %v", c.argv, device, words, isRun)
		}
	}
}

// otherInvoker is the invoker an Invoker hands every command but a run.
type otherInvoker struct {
	argv  []string
	stdin []byte
}

func (o *otherInvoker) Invoke(_ context.Context, argv []string, stdin []byte) ([]byte, int, error) {
	o.argv, o.stdin = argv, stdin
	return []byte("other\n"), 7, nil
}

func TestInvokerHandsEveryOtherCommandToElse(t *testing.T) {
	other := &otherInvoker{}
	invoker := Invoker{Runner: NewRunner("", "", nil, nil, 0, false), Else: other}
	out, code, err := invoker.Invoke(t.Context(), []string{"--json", "--device", "sim-9", "look"}, []byte("in"))
	if err != nil || code != 7 || string(out) != "other\n" || !slices.Equal(other.argv, []string{"--json", "--device", "sim-9", "look"}) ||
		string(other.stdin) != "in" {
		t.Fatalf("other command = %q %d %v; else saw %q %q", out, code, err, other.argv, other.stdin)
	}
	// a run is this process's own: as root it is refused here, and Else never sees it
	other.argv = nil
	_, code, err = invoker.Invoke(t.Context(), []string{"--json", "run", "-"}, []byte("return 1"))
	if err != nil || code != 2 || other.argv != nil {
		t.Fatalf("run = %d %v; else saw %q", code, err, other.argv)
	}
}

func TestLookupInReadsTheFirstEntryOfAName(t *testing.T) {
	lookup := LookupIn([]string{"A=1", "B=", "A=2", "NOVALUE", "C=x=y"})
	for _, c := range []struct {
		key, value string
		found      bool
	}{
		{"A", "1", true}, {"B", "", true}, {"C", "x=y", true}, {"NOVALUE", "", true}, {"D", "", false}, {"", "", false},
	} {
		if value, found := lookup(c.key); value != c.value || found != c.found {
			t.Errorf("lookup(%q) = %q %v, want %q %v", c.key, value, found, c.value, c.found)
		}
	}
}

func named(device string) *string { return &device }

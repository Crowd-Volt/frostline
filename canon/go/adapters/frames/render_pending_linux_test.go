package frames

import "testing"

// The Indium layer writes "<0|1> <seq>\n"; anything else is a record the host does not trust, and a caller ignores it.
func TestRenderPendingRecordParsesOnlyTheExactForm(t *testing.T) {
	t.Parallel()
	for in, want := range map[string]RenderPending{"1 3\n": {Pending: true, Seq: 3}, "0 18446744073709551615\n": {Seq: 1<<64 - 1}} {
		got, ok := parseRenderPending([]byte(in))
		if !ok || got != want {
			t.Errorf("%q: %+v %v", in, got, ok)
		}
	}
	for _, in := range []string{"", "1\n", "1 3", "2 3\n", "1  3\n", "1 -3\n", "1 3\n\n", "11 3\n", "1 x\n"} {
		if got, ok := parseRenderPending([]byte(in)); ok {
			t.Errorf("%q read as %+v", in, got)
		}
	}
}

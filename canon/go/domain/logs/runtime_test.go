package logs

import "testing"

// The queue library of the runtime tells of itself in the app's stderr: no line of the app.
func TestLinesOfTheRuntimesQueueAreNotTheApps(t *testing.T) {
	for line, want := range map[string]bool{
		"libkqueue: udata-specific registration kept at close (EV_VANISHED, D372) filter=-1 ident=46 n=1 (lab 3 0221)": true,
		"libkqueue: knote_copyout failed filter=-8 ident=7 errno=3 (event dropped)":                                    true,
		"2027-01-02 11:06:13.111 My App[12:34ab] libkqueue: is what the app talks of":                                  false,
		"libkqueue is slow today": false,
	} {
		if got := RuntimeLine(line); got != want {
			t.Errorf("%q: the runtime's is %v, want %v", line, got, want)
		}
	}
}

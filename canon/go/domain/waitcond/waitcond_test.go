package waitcond

import "testing"

func TestParseKeepsThePythonWords(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		cond  string
		arg   string
		err   string
		words []string
	}{
		{words: []string{"ready"}, cond: "ready"},
		{words: []string{"up"}, cond: "ready"},
		{words: []string{"first-frame"}, cond: "first-ui"},
		{words: []string{"run-done", "agent-1"}, cond: "run-done", arg: "agent-1"},
		{words: []string{"job:agent-1"}, cond: "run-done", arg: "agent-1"},
		{words: []string{"file", "/tmp/x"}, cond: "file", arg: "/tmp/x"},
		{err: "wait --for needs a condition: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"redy"}, err: "no condition 'redy' (did you mean ready?); conditions: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"zzzzzz"}, err: "no condition 'zzzzzz'; conditions: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"run-done"}, err: "wait --for run-done needs NAME: frostline wait --for run-done NAME"},
		{words: []string{"file"}, err: "wait --for file needs PATH: frostline wait --for file PATH"},
		{words: []string{"ready", "x"}, err: "wait --for ready takes no argument (got 'x')"},
		{words: []string{"file", "a", "b"}, err: "wait --for takes one condition (got file a b)"},
		// one quoted word is never split: the shell's `--for "run-done r1"` names no condition and runs nothing
		{words: []string{"run-done r1"}, err: "no condition 'run-done r1' (did you mean run-done?); conditions: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"file:/a b"}, cond: "file", arg: "/a b"},
	} {
		cond, arg, _, err := Parse(tc.words)
		if cond != tc.cond || arg != tc.arg || err != tc.err {
			t.Errorf("%v: %q %q %q, want %q %q %q", tc.words, cond, arg, err, tc.cond, tc.arg, tc.err)
		}
	}
}

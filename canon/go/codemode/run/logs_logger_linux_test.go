package run

import "testing"

// A script learns from its first native read that the app's Logger lines are off, in the core's own words; a reply that does not say it
// gets nothing made up.
func TestAScriptReadsThatLoggerLinesAreOff(t *testing.T) {
	t.Parallel()
	const words = "the app's Logger and os_log lines are off in this launch"
	reply := func(more map[string]any) map[string]any {
		raw := map[string]any{"ok": true, "cursor": "1:2:3", "lines": []any{"a line"}, "truncated": false}
		for key, value := range more {
			raw[key] = value
		}
		return (&Broker{logCursors: map[string]string{}}).logsReply(&call{}, raw, "native", 5)
	}
	if got := reply(map[string]any{"logger": words}); got["logger"] != words || got["ok"] != true {
		t.Errorf("the script reads %v", got)
	}
	for _, more := range []map[string]any{nil, {"logger": 7}} {
		if got, told := reply(more)["logger"]; told {
			t.Errorf("%v: made up %v", more, got)
		}
	}
}

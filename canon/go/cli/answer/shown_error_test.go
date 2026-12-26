package answer

import (
	"bytes"
	"strings"
	"testing"
)

// An app that shows a JavaScript error counts as started (ready_by "js-error"); the error stands in ready_reason alone.
func TestAShortUpSaysThatTheAppShowsAnError(t *testing.T) {
	for _, why := range []string{
		`"ready_by":"js-error","ready_reason":"the app shows a JavaScript error: TypeError: undefined cannot be used as a constructor."`,
		`"ready_by":"system-alert","ready_reason":"a system alert is on screen (Allow \"Fern\" to use your location?): the app is inactive behind it"`,
	} {
		var out bytes.Buffer
		a := &Writer{Out: &out, command: "up", short: true}
		_, _ = a.Write([]byte(`{"ok":true,"state":"ready","app":{"display":"Fern"},"device":"d1",` + why + "}\n"))
		if !strings.Contains(out.String(), "ready_reason") {
			t.Errorf("the agent reads %s", out.String())
		}
	}
	var out bytes.Buffer
	a := &Writer{Out: &out, command: "up", short: true}
	_, _ = a.Write([]byte(`{"ok":true,"state":"ready","device":"d1","ready_by":"settled","ready_reason":"no ui-ready milestone 6.0 s after first UI; frame quiet"}` + "\n"))
	if strings.Contains(out.String(), "ready_reason") {
		t.Errorf("a calm start keeps its reason: %s", out.String())
	}
}

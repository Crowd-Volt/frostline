//go:build linux

package run

import (
	"fmt"
	"testing"

	"frostline/codemode/runjson"
)

// A script accepts an unread part of the app with allowUnread, and the command line gets --allow-unread.
func TestAllowUnreadReachesTheCommandLine(t *testing.T) {
	device := func([]string, [][]string) runjson.Object { return runjson.Object{"ok": true} }
	_, events := tyRun(t, `
d.expect({gone: "Loading", allowUnread: true});
d.wait({label: "Loading", gone: true, allowUnread: true});
d.wait("Loading", {gone: true});
`, "ts", device, nil, nil)
	want := `[["expect" "--allow-unread" "--gone=Loading"] ["wait" "--allow-unread" "--gone" "--" "Loading"] ["wait" "--gone" "--" "Loading"]]`
	if got := fmt.Sprintf("%q", events); got != want {
		t.Errorf("the calls were %s, want %s", got, want)
	}
}

package observeverbs

import (
	"testing"

	"frostline/schema"
)

// A script says source: "native"; the command's reader writes --source native for it. Each name is the switch of that name.
func TestLogsTakeTheSourceByItsName(t *testing.T) {
	on := func(flag *bool) bool { return flag != nil && *flag }
	for source, want := range map[string][2]bool{"js": {}, "native": {true, false}, "app-stdout": {false, true}} {
		given := &schema.LogsArgs{Source: &source}
		got := bySource(given)
		if native, app := on(got.Native), on(got.AppStdout); native != want[0] || app != want[1] {
			t.Errorf("--source %s reads native=%v app-stdout=%v", source, native, app)
		}
		if given.Native != nil || given.AppStdout != nil {
			t.Errorf("--source %s changed the call's own arguments", source)
		}
	}
	yes := true
	if got := bySource(&schema.LogsArgs{Native: &yes}); !on(got.Native) {
		t.Error("--native is lost")
	}
}

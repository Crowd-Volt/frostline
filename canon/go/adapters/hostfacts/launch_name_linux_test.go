package hostfacts

import (
	"encoding/json"
	"testing"
)

func TestLaunchNameKeepsOnlyARunnersName(t *testing.T) {
	const good = "20261125T101112Z-ab12"
	for text, want := range map[string]string{
		`"/run/state/demoapp-launch/r/` + good + `"`: good,
		`"` + good + `"`:                       good,
		`null`:                                 "",
		`7`:                                    "",
		`""`:                                   "",
		`"/run/state/control"`:                 "",
		`"/run/state/r/` + good + `/.."`:       "",
		`"/run/state/r/20261125T101112Z-AB12"`: "",
	} {
		var record struct {
			Launch LaunchName `json:"app_run"`
		}
		if err := json.Unmarshal([]byte(`{"app_run":`+text+`}`), &record); err != nil || record.Launch.name != want {
			t.Errorf("%s: %q, %v", text, record.Launch.name, err)
		}
	}
}

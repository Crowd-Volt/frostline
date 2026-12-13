package hostfacts

import (
	"bytes"
	"encoding/json"
	"testing"
)

// A recipe an older kit kept with diagnostic words is read without them, so `app list` shows what `up` replays now;
// commitprobe, ukmarkonly, noviewsvc, nolocation, nocc and monpng are retired words (#2352, item 6's launch path) and job.
// a retired prefix: the runner refuses them, a stored recipe still sheds them
// (test_dj_launch_recipe's Diagnostics, the Python read of the same record).
func TestLaunchSettingsDropDiagnosticWords(t *testing.T) {
	for stored, want := range map[string]string{
		`{"recipe":{"variant":"lean+frameprobe+uisdark","minutes":60,"_owner":"bob"}}`: `{"recipe":{"minutes":60,"variant":"lean+uisdark"}}`,
		`{"recipe":{"variant":"commitprobe+pbrec","timezone":"Asia/Kathmandu"}}`:       `{"recipe":{"timezone":"Asia/Kathmandu"}}`,
		`{"recipe":{"variant":"logs.lsd+lean+debuglogs.tccd+ukmarkonly"}}`:             `{"recipe":{"variant":"lean"}}`,
		`{"recipe":{"variant":"core-d56+lean"}}`:                                       `{"recipe":{"variant":"lean"}}`,
		`{"recipe":{"variant":"noviewsvc+indiummetal+nolocation"}}`:                    `{"recipe":{"variant":"indiummetal"}}`,
		`{"recipe":{"variant":"indiummetal","at":1}}`:                                  `{"recipe":{"at":1,"variant":"indiummetal"}}`,
		`{"recipe":{"variant":"nocc+lean+job.com.apple.geod+monpng"}}`:                 `{"recipe":{"variant":"lean"}}`,
	} {
		var got, exp any
		if json.Unmarshal(launchSettings([]byte(stored)), &got) != nil || json.Unmarshal([]byte(want), &exp) != nil {
			t.Fatalf("%s: not JSON", stored)
		}
		g, _ := json.Marshal(got)
		e, _ := json.Marshal(exp)
		if !bytes.Equal(g, e) {
			t.Fatalf("%s: got %s, want %s", stored, g, e)
		}
	}
}

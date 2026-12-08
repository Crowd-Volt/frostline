package teambox

import (
	"os"
	"path/filepath"
	"testing"
)

// The namespace record decides when it is there (a garbled or unreadable one says team); without it the host's team.json does.
func TestTheNamespaceRecordDecidesThenTheHostsTeamFile(t *testing.T) {
	for _, c := range []struct {
		name, record string
		teamFile     bool
		want         bool
	}{
		{"record says team, no team file", `{"team":true}`, false, true},
		{"record says one account, a team file", `{"team":false}`, true, false},
		{"garbled record", `{`, false, true},
		{"a record that is no object", `null`, false, true},
		{"a record without team", `{"uid":1000}`, true, false},
		{"team that is not a boolean", `{"team":0}`, false, true},
		{"no record, a team file", "", true, true},
		{"no record, no team file", "", false, false},
		{"unreadable record", "dir", false, true},
	} {
		dir := t.TempDir()
		record, team := filepath.Join(dir, "userns.json"), filepath.Join(dir, "team.json")
		switch c.record {
		case "":
		case "dir":
			if err := os.Mkdir(record, 0o700); err != nil {
				t.Fatal(err)
			}
		default:
			if err := os.WriteFile(record, []byte(c.record), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if c.teamFile {
			if err := os.WriteFile(team, []byte(`{}`), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if got := Is(record, team); got != c.want {
			t.Errorf("%s: %v", c.name, got)
		}
	}
}

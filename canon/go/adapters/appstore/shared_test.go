//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestOnlyATeamBoxRefusesSharedApps(t *testing.T) {
	dir := t.TempDir()
	s := Store{State: t.TempDir(), TeamFile: filepath.Join(dir, "team.json"), NamespaceRecord: filepath.Join(dir, "userns.json")}
	if refusal := s.SharedRefusal(); refusal != nil {
		t.Fatalf("a box of one account refused: %s", refusal.What)
	}
	write(t, s.TeamFile, `{}`)
	refusal := s.SharedRefusal()
	if refusal == nil || !strings.Contains(refusal.Next, "each member adds the app themselves") {
		t.Fatalf("a team box answered %+v", refusal)
	}
}

// The core runs in the account's namespace, where /etc/frostline has the namespace record and no team.json.
func TestInsideANamespaceTheRecordSaysWhetherTheBoxHasATeam(t *testing.T) {
	for _, tc := range []struct {
		name, record string
		refused      bool
	}{
		{"a team box", `{"uid": 1000, "net": 2, "team": true}`, true},
		{"a box of one account", `{"uid": 1000, "net": 0, "team": false}`, false},
		{"a record without the member", `{"uid": 1000}`, false},
		{"a record that cannot be read", `{"team": `, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			s := Store{State: t.TempDir(), TeamFile: filepath.Join(dir, "team.json"), NamespaceRecord: filepath.Join(dir, "userns.json")}
			write(t, s.NamespaceRecord, tc.record)
			if refused := s.SharedRefusal() != nil; refused != tc.refused {
				t.Fatalf("refused = %v with %s", refused, tc.record)
			}
		})
	}
}

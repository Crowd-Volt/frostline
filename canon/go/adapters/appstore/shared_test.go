//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOnlyATeamBoxRefusesSharedApps(t *testing.T) {
	record := filepath.Join(t.TempDir(), "team.json")
	s := Store{State: t.TempDir(), TeamFile: record}
	if refusal := s.SharedRefusal(); refusal != nil {
		t.Fatalf("a box of one account refused: %s", refusal.What)
	}
	if err := os.WriteFile(record, []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	refusal := s.SharedRefusal()
	if refusal == nil || !strings.Contains(refusal.Next, "each member adds the app themselves") {
		t.Fatalf("a team box answered %+v", refusal)
	}
}

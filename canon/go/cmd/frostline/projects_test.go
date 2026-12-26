package main

import (
	"testing"

	"frostline/api/wire"
	"frostline/cli/coderun"
)

// A script opens a project only where its caller could run `frostline rn up` itself.
func TestOnlyACallerOfTheAccountsOwnOpensAProject(t *testing.T) {
	under := func(marks ...string) *frontend {
		return &frontend{lookupEnv: func(key string) (string, bool) {
			for _, mark := range marks {
				if key == mark {
					return "1", true
				}
			}
			return "", false
		}}
	}
	if under().projects(coderun.Projects{Own: true}) == nil {
		t.Error("a shell of the account's own opens none")
	}
	for _, mark := range originMarkers {
		opens := under(mark.key).projects(coderun.Projects{Own: true}) != nil
		if opens != (mark.origin == wire.OriginExtension) {
			t.Errorf("under %s a run opens a project: %v", mark.key, opens)
		}
	}
}

package service

import (
	"errors"
	"testing"

	"frostline/session"
)

// SEC-3424-delta F1: sessa launches again dev, which it holds from its ended run-0. Once the launch's run-1 is live and before its
// Launched, custody keeps dev sessa's: another session's look is refused and its claim is ErrOwned, and sessa's own call runs.
func TestCustodyKeepsALaunchAgainUnderWay(t *testing.T) {
	state := t.TempDir()
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []session.ID{"sessa", "sessb"} {
		if _, err := store.Start(id, session.StartOptions{Kind: session.KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	run, live := "", false
	book := store.WithCurrent(func(string) (string, bool) { return run, live })
	s := &Server{cfg: Config{AgentSessions: book}}
	if err := book.ClaimStarted("sessa", &session.Started{Name: "dev", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	run, live = "run-0", true
	if err := book.Launched("sessa", "dev", "run-0"); err != nil {
		t.Fatal(err)
	}
	live = false // sessa's down: its kept claim holds run-0
	if err := book.ClaimStarted("sessa", &session.Started{Name: "dev", Ends: session.EndsSession}); err != nil {
		t.Fatal(err)
	}
	run, live = "run-1", true // the launch again wrote its run; Launched has not answered yet
	if d := custodyOf(s, "sessb", "dev"); d == nil {
		t.Error("sessb's look on dev was served while sessa's launch again of it was under way")
	}
	if d := custodyOf(s, "sessa", "dev"); d != nil {
		t.Errorf("sessa's own look on dev was refused: %s", d.Message)
	}
	if err := book.ClaimStarted("sessb", &session.Started{Name: "dev", Ends: session.EndsSession}); !errors.Is(err, session.ErrOwned) {
		t.Errorf("sessb's claim of dev during sessa's launch again = %v, want ErrOwned", err)
	}
}

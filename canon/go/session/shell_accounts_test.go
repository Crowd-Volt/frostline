package session

import "testing"

// Two more accounts in the row of parents: what another account's process started is not told a session, on either side of the agent.
func TestShellOfAcrossAccounts(t *testing.T) {
	for name, c := range map[string]string{
		"a command that came back from another account": `
			100 50 claude
			110 100 frostline
			120 100 bash bash -c TEXT
			130 120 runuser uid=1001
			900 130 frostline`,
		"a server that the agent starts as another account": `
			100 50 claude
			110 100 frostline uid=1001
			120 100 bash bash -c TEXT
			900 120 frostline`,
	} {
		began := int64(110)
		if got, _ := shellOf([]*Record{{ID: "a", PID: 110, PIDStart: &began}}, 900, table(t, c)); got != nil {
			t.Errorf("%s: session %s", name, got.ID)
		}
	}
}

package lifecycleverbs

import (
	"context"
	"testing"

	"frostline/service"
	agentsession "frostline/session"
)

// SEC-3418 L2: a core whose session store could not be opened (AccountBook's nil) still gives fork and relaunch an owner check,
// whose owners of every device not an a-ID are unreadable: a fork NAME is not reachable, never let through for want of a book.
func TestAForkWithNoStoreReachesNoDevice(t *testing.T) {
	t.Setenv(agentsession.ScopeEnv, "!not a scope") // Open refuses: AccountBook is nil
	f := newFork(nil, nil, nil, nil, nil, nil, &Reads{})
	if f.Owners == nil {
		t.Fatal("a fork with no store has no owner check")
	}
	owners := f.Owners(context.Background()).Owners("dev-x")
	if len(owners) != 1 || !agentsession.IsUnreadable(owners[0]) {
		t.Errorf("Owners(dev-x) with no store = %v, want the unreadable owner", owners)
	}
	c := &service.Request{Caller: service.Caller{RunOwnerOnly: true, Session: "sessa"}}
	if f.reachable(context.Background(), c, "dev-x") {
		t.Error("dev-x is reachable for sessa's fork with no store")
	}
	if got := f.Owners(context.Background()).Owners("a-sessa"); len(got) != 1 || got[0] != "sessa" {
		t.Errorf("Owners(a-sessa) with no store = %v", got)
	}
}

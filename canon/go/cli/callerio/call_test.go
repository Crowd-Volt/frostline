package callerio

import "testing"

func TestActingForIsTheServiceCLIsCallerOnly(t *testing.T) {
	env := func(key string) string { return map[string]string{"SUDO_USER": "alice"}[key] }
	if got := ActingFor(true, env); got != "alice" {
		t.Fatalf("the service-side CLI acts for the account sudo or the core named: %q", got)
	}
	if got := ActingFor(false, env); got != "" {
		t.Fatalf("a front run by anyone else names nobody: %q", got)
	}
	if got := ActingFor(true, func(string) string { return "" }); got != "" {
		t.Fatalf("a kit job has no SUDO_USER and names nobody: %q", got)
	}
}

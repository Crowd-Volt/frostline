package main

import (
	"slices"
	"testing"
)

func TestGuestOperationsMatchBrokerAllowlist(t *testing.T) {
	allowlist := []string{"appearance", "autopsy", "back", "devices", "down", "inspect", "key", "locate", "logs", "look", "net_probe", "open_url", "recipe", "relaunch", "rotate", "rows", "screenshot", "snapshot", "svc", "swipe", "take", "tap", "tree", "type", "up", "verb", "wait"}
	registered := brokerRegistry(allowlist).List()
	slices.Sort(registered)
	if !slices.Equal(registered, allowlist) {
		t.Fatalf("registered guest operations: %v", registered)
	}
}

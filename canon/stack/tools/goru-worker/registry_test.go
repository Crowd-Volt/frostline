package main

import (
	"slices"
	"testing"
)

func TestGuestOperationsMatchBrokerAllowlist(t *testing.T) {
	allowlist := []string{"autopsy", "back", "key", "locate", "logs", "look", "net_probe", "open_url", "recipe", "rows", "svc", "swipe", "take", "tap", "tree", "type", "wait"}
	registered := brokerRegistry(allowlist).List()
	slices.Sort(registered)
	if !slices.Equal(registered, allowlist) {
		t.Fatalf("registered guest operations: %v", registered)
	}
}

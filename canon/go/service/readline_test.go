package service

import (
	"slices"
	"strings"
	"testing"
)

// The verbs that take no place in a device's queue, by name: one added here by its role alone would run beside a device's mutations.
// `wait` and `_shot` are exempt from the owner check and still read a device's screen, or carry what its last input left.
func TestTheVerbsAboutNoDevice(t *testing.T) {
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	var reads, others []string
	for name := range m.verbs {
		verb, ok := m.verbs[name]
		if !ok {
			t.Fatalf("%s left the manifest while it was read", name)
		}
		switch {
		case !aboutNoDevice(&verb) || strings.HasPrefix(name, "_"):
		case isRead(name):
			reads = append(reads, name)
		default:
			others = append(others, name)
		}
	}
	slices.Sort(reads)
	slices.Sort(others)
	if want := []string{"app list", "device list", "device types", "help", "run", "version"}; !slices.Equal(reads, want) {
		t.Errorf("reads that wait in the account's line: %q, want %q", reads, want)
	}
	if want := []string{"app add", "app remove", "artifacts", "device claim", "mcp", "setup", "token", "update"}; !slices.Equal(others, want) {
		t.Errorf("other calls: %q, want %q", others, want)
	}
}

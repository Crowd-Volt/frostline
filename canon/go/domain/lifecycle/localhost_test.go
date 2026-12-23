package lifecycle

import (
	"maps"
	"testing"
)

func TestADevicesReplacementHasTheSameLocalhost(t *testing.T) {
	for variant, want := range map[string]map[string]any{
		"lean+ownlocalhost": {"app": "A", "own_localhost": true}, "machinelocalhost": {"app": "A", "machine_localhost": true},
		"lean": {"app": "A"}, "": {"app": "A"}, "notownlocalhost": {"app": "A"},
	} {
		words := map[string]any{"app": "A"}
		if SameLocalhost(words, variant); !maps.Equal(words, want) {
			t.Errorf("%q: %v", variant, words)
		}
	}
}

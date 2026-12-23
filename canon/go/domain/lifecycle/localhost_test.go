package lifecycle

import "testing"

func TestADevicesReplacementHasTheSameLocalhost(t *testing.T) {
	for variant, want := range map[string]string{
		"lean+ownlocalhost": "own_localhost", "machinelocalhost": "machine_localhost", "lean": "", "": "", "notownlocalhost": "",
	} {
		if word := LocalhostWord(variant); word != want {
			t.Errorf("%q: %q", variant, word)
		}
	}
}

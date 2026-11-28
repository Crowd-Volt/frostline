package rn

import "testing"

// Root's listeners are accepted for Docker's published ports; every other account's are refused, also behind a root reading.
func TestBackendOwnerAllowed(t *testing.T) {
	const self, other = 1000, 1001
	for _, test := range []struct {
		listeners map[int]bool
		name      string
		peer      int
		known     bool
		want      bool
	}{
		{nil, "own accepted connection", self, true, true},
		{map[int]bool{other: true}, "another account's accepted connection", other, true, false},
		{map[int]bool{self: true}, "no table row", 0, false, false},
		{map[int]bool{0: true}, "docker-proxy: root listens", 0, true, true},
		{map[int]bool{self: true}, "own listener not yet accepted", 0, true, true},
		{map[int]bool{other: true}, "another account's listener not yet accepted", 0, true, false},
		{map[int]bool{0: true, other: true}, "another account beside root on the port", 0, true, false},
		{map[int]bool{}, "root reading with no listener", 0, true, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			if got := backendOwnerAllowed(self, test.peer, test.known, func() map[int]bool { return test.listeners }); got != test.want {
				t.Fatalf("allowed = %v, want %v", got, test.want)
			}
		})
	}
}

package view

import (
	"strings"
	"testing"
)

// A browser on a person's own machine cannot open the box's loopback address: the line that carries the port there comes with
// the link.
func TestTheLinkSaysHowToOpenIt(t *testing.T) {
	for _, tc := range []struct {
		name, listen, user, want string
		ssh                      bool
	}{
		{"on the box", "127.0.0.1:41733", "dev", "Open it in a browser here. ", false},
		{"over ssh", "127.0.0.1:41733", "dev", "\n  ssh -N -L 41733:127.0.0.1:41733 dev@BOX\n", true},
		{"over ssh, no user name known", "127.0.0.1:41733", "", " you@BOX\n", true},
		{"over ssh, another address", "192.0.2.7:41733", "dev", "Open it in a browser that can reach this address. ", true},
	} {
		got := said(tc.listen, tc.ssh, tc.user)
		if !strings.Contains(got, tc.want) || !strings.HasSuffix(got, keepLink) || strings.Contains(got, "ssh -N") != strings.Contains(tc.want, "@BOX") {
			t.Errorf("%s: %q", tc.name, got)
		}
	}
}

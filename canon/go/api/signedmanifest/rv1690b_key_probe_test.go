package signedmanifest

// REVIEW-1690b probe B1 (goes in canon/go/api/signedmanifest/). The core's manifest-signing key must live under a $STATE
// directory that frostline_nsguard.py hides from every device tree. Device trees run as the service uid (REVIEW-1684 #13),
// so file modes do not keep them out: only the nsguard hide list does (MANDATORY_STATE_HIDES; the core's SQLite store sits
// under control-socket for this reason, cmd/frostline-core/owner_store.go:33). A key in the root of $STATE can be read by
// any app a member launches. Whoever holds that key and the member serve's TLS key (anything running as the member, the
// REVIEW-1690 B2 attacker) can then sign a manifest with seq+1 and push any binary to that member's laptop.
//
// If the fix keeps Signer as it is and passes the core a hidden State directory instead, move this check to the core's
// construction (cmd/frostline-core main.go) rather than deleting it.

import (
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// nsguardStateHides mirrors stack/tools/frostline_nsguard.py MANDATORY_STATE_HIDES.
var nsguardStateHides = []string{"view", "control-socket", "core-io"}

func TestRV1690bSigningKeyHiddenFromDeviceTrees(t *testing.T) {
	state, kit := t.TempDir(), t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "linux-arm64.sha256"), []byte(strings.Repeat("a", 64)+"\n"), 0o644); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	s := &Signer{State: state, Kit: kit}
	if _, err := s.Signed(); err != nil {
		t.Fatal(err)
	}
	var exposed []string
	err := filepath.WalkDir(state, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		rel, _ := filepath.Rel(state, path)
		top, _, nested := strings.Cut(rel, string(filepath.Separator))
		if !nested || !slices.Contains(nsguardStateHides, top) {
			exposed = append(exposed, rel)
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, rel := range exposed {
		if strings.Contains(rel, "key") {
			t.Errorf("the manifest-signing key is at $STATE/%s, which nsguard does not hide from device trees (service uid): any app can read it", rel)
		}
	}
}

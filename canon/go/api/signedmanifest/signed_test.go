package signedmanifest

import (
	"crypto/ed25519"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testKit(t *testing.T, digests map[string]string) string {
	t.Helper()
	kit := t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o750); err != nil {
		t.Fatal(err)
	}
	for target, d := range digests {
		if err := os.WriteFile(filepath.Join(dir, target+".sha256"), []byte(d+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return kit
}

func TestVerifyRefusesDamagedKeysAndSignatures(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	fp := KeyFingerprint(pub)
	m := SignManifest(priv, 3, map[string]string{"linux-arm64": strings.Repeat("a", 64)})
	if err = m.Verify(fp); err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*Manifest){
		"truncated key":       func(m *Manifest) { m.Key = m.Key[:len(m.Key)-8] },
		"truncated signature": func(m *Manifest) { m.Sig = m.Sig[:len(m.Sig)-8] },
		"empty":               func(m *Manifest) { m.Key, m.Sig = "", "" },
		"other seq":           func(m *Manifest) { m.Seq++ },
		"other digest":        func(m *Manifest) { m.Targets = map[string]string{"linux-arm64": strings.Repeat("b", 64)} },
		"extra target":        func(m *Manifest) { m.Targets = map[string]string{"linux-arm64": strings.Repeat("a", 64), "x": "y"} },
	} {
		bad := m
		bad.Targets = map[string]string{"linux-arm64": strings.Repeat("a", 64)}
		mutate(&bad)
		if bad.Verify(fp) == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if m.Verify(strings.Repeat("0", 64)) == nil || m.Verify("") == nil {
		t.Error("a wrong or empty fingerprint was accepted")
	}
}

func TestPayloadIsCanonical(t *testing.T) {
	m := Manifest{Seq: 7, Targets: map[string]string{"b": "2", "a": "1"}}
	if got, want := string(m.payload()), manifestContext+"7\na 1\nb 2\n"; got != want {
		t.Fatalf("payload %q, want %q", got, want)
	}
}

func TestPinSetIsOrderFreeAndNamesTheDigests(t *testing.T) {
	x := map[string]string{"linux-arm64": strings.Repeat("a", 64), "darwin-arm64": strings.Repeat("b", 64)}
	y := map[string]string{"darwin-arm64": strings.Repeat("b", 64), "linux-arm64": strings.Repeat("a", 64)}
	if PinSet(x) != PinSet(y) || len(PinSet(x)) != 64 {
		t.Fatal("pin set depends on map order")
	}
	y["linux-arm64"] = strings.Repeat("c", 64)
	if PinSet(x) == PinSet(y) {
		t.Fatal("pin set ignores a digest")
	}
	m := SignManifest(ed25519.NewKeyFromSeed(make([]byte, 32)), 9, x)
	if m.PinSet() != PinSet(x) {
		t.Fatal("manifest pin set differs from the helper's")
	}
}

func TestSignerKeepsItsFilesUnderTheHiddenDirectoryAndChecksTheKey(t *testing.T) {
	state := t.TempDir()
	kit := testKit(t, map[string]string{"linux-arm64": strings.Repeat("a", 64)})
	s := &Signer{State: state, Kit: kit}
	first, err := s.Signed()
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(state, StateDir)
	for _, name := range []string{signerKeyFile, signerSeqFile} {
		if _, serr := os.Stat(filepath.Join(dir, name)); serr != nil {
			t.Errorf("%s is not under %s: %v", name, StateDir, serr)
		}
		if _, serr := os.Stat(filepath.Join(state, name)); serr == nil {
			t.Errorf("%s is in the state root", name)
		}
	}
	seq := filepath.Join(dir, signerSeqFile)
	before, err := os.Stat(seq)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = s.Signed(); err != nil {
		t.Fatal(err)
	}
	after, err := os.Stat(seq)
	if err != nil {
		t.Fatal(err)
	}
	if !after.ModTime().Equal(before.ModTime()) || !os.SameFile(before, after) {
		t.Error("an unchanged record was rewritten")
	}
	if err = os.Chmod(filepath.Join(dir, signerKeyFile), 0o640); err != nil { //nolint:gosec // G302: the test opens it
		t.Fatal(err)
	}
	if _, err = (&Signer{State: state, Kit: kit}).Signed(); err == nil {
		t.Fatal("a group-readable key was used")
	}
	if first.Seq != 1 {
		t.Fatalf("first seq %d", first.Seq)
	}
}

// The directory the signer uses must be one nsguard hides from every device tree (they run as the service uid, so file modes
// do not keep them out of the state root). Reading the list from the python source breaks this test when either side moves.
func TestSignerDirectoryIsInNsguardsMandatoryHides(t *testing.T) {
	src, err := os.ReadFile("../../../stack/tools/frostline_nsguard.py")
	if err != nil {
		t.Skipf("the kit tools are not beside this tree: %v", err)
	}
	var line string
	for _, l := range strings.Split(string(src), "\n") {
		if strings.HasPrefix(l, "MANDATORY_STATE_HIDES = ") {
			line = l
		}
	}
	if !strings.Contains(line, "'"+StateDir+"'") {
		t.Fatalf("%q is not in nsguard's mandatory hides: %s", StateDir, line)
	}
}

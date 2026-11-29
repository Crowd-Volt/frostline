// REVIEW-1785 B2: Norm is Python's str.casefold-based norm (expected values from python3: re.sub(r"[^0-9a-z]+", "", s.casefold())).
package lifecycle

import "testing"

func TestProbeNormIsCasefold(t *testing.T) {
	// Python: re.sub(r'[^0-9a-z]+', '', s.casefold())
	for in, py := range map[string]string{"Straße": "strasse", "ﬁle": "file", "ǅemo": "emo", "ΣΑΣ": "", "Kelvin": "kelvin"} {
		if got := Norm(in); got != py {
			t.Errorf("Norm(%q) = %q, Python norm %q", in, got, py)
		}
	}
	alice := "alice"
	apps := []App{
		{Name: "alice/Strae", Owner: &alice, Display: "Strae", Path: "/a/alice/Strae.app"},
		{Name: "alice/Road", Owner: &alice, Display: "Straße", Path: "/a/alice/Road.app"},
	}
	got, ok := ResolveApp(apps, "Straße", "alice", false)
	t.Logf("remove Straße -> %q %v (stock: alice/Road)", got.Name, ok)
	if got.Name != "alice/Road" {
		t.Errorf("a different app of the caller's is picked than stock picks")
	}
}

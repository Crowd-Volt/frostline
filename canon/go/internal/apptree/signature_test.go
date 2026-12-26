package apptree_test

import (
	"io/fs"
	"testing"
	"testing/fstest"

	"frostline/internal/apptree"
)

// The value is what the words in the comment of Signature print for these files (GNU coreutils), as tests/test_content_signature.py asks
// it of the runtime's side: names that another order would mix up, two that sha256sum writes escaped, and what an app is filed without.
func TestSignatureIsWhatTheWordsPrint(t *testing.T) {
	app := fstest.MapFS{"Runner": {Data: []byte("binary")}, "Res/._a.txt": {Data: []byte("left out")}, ".DS_Store": {Data: []byte("left out")},
		"link": {Data: []byte("Runner"), Mode: fs.ModeSymlink}}
	for _, name := range []string{"Res/a.txt", "Res-b.txt", "Res.txt", "Ä.txt", "z z.txt", "Res/de.lproj/x", "back\\slash", "new\nline"} {
		app[name] = &fstest.MapFile{Data: []byte(name)}
	}
	const words = "5bfd7d8925a87927101386c1c69dea7e5f5a361d4d5fc5c9cac7db062e0df6fb"
	if sig, err := apptree.Signature(app); err != nil || sig != words {
		t.Fatalf("%s, %v", sig, err)
	}
	app["Runner"] = &fstest.MapFile{Data: []byte("binarY")}
	if sig, err := apptree.Signature(app); err != nil || sig == words {
		t.Fatalf("%s, %v", sig, err)
	}
	if _, err := apptree.Signature(gone{app}); err == nil {
		t.Fatal("a file that cannot be read")
	}
}

type gone struct{ fstest.MapFS }

func (g gone) Open(name string) (fs.File, error) {
	if name == "Res.txt" {
		return nil, fs.ErrNotExist
	}
	return g.MapFS.Open(name) //nolint:wrapcheck // the test's own
}

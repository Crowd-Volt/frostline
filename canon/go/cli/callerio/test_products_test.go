package callerio

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/schema"
)

func TestTheProductsArchiveIsTheNamedFolderWhenItHoldsTheXctestrunElseTheOneBesideIt(t *testing.T) {
	t.Parallel()
	root := t.TempDir()
	products := filepath.Join(root, "Products")
	beside := filepath.Join(root, "Debug-iphonesimulator")
	for _, dir := range []string{products, filepath.Join(beside, "Demo.xctest")} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	for _, f := range []string{filepath.Join(products, "Demo.xctestrun"), filepath.Join(beside, "._Demo.xctestrun")} {
		if err := os.WriteFile(f, nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for name, tc := range map[string]struct{ named, want string }{
		"the folder with the .xctestrun": {products, products},
		"the .xctestrun file":            {filepath.Join(products, "Demo.xctestrun"), products},
		"a bundle beside the others":     {filepath.Join(beside, "Demo.xctest"), beside},
		"a folder with only AppleDouble": {beside, root},
	} {
		if got := testBase(tc.named); got != tc.want {
			t.Errorf("%s: %s, want %s", name, got, tc.want)
		}
	}
}

func TestATestWithNoEvidenceFolderGetsOneOfItsOwnButAListDoesNot(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	cwd := t.TempDir()
	t.Chdir(cwd)
	args := schema.RawArgs{"target": json.RawMessage(`"/p"`)}
	if err := defaultEvidence(args, ""); err != nil {
		t.Fatal(err)
	}
	var made string
	if err := json.Unmarshal(args["evidence_dir"], &made); err != nil || filepath.Dir(made) != cwd || !strings.HasPrefix(filepath.Base(made), "frostline-test-") {
		t.Fatalf("evidence folder %q: %v", made, err)
	}
	if info, err := os.Stat(made); err != nil || !info.IsDir() {
		t.Fatalf("the folder is not there: %v", err)
	}
	named := schema.RawArgs{"evidence_dir": json.RawMessage(`"/mine"`)}
	if err := defaultEvidence(named, ""); err != nil || string(named["evidence_dir"]) != `"/mine"` {
		t.Fatalf("a named folder was replaced: %s %v", named["evidence_dir"], err)
	}
	list := schema.RawArgs{"list": json.RawMessage(`true`)}
	if err := defaultEvidence(list, ""); err != nil || list["evidence_dir"] != nil {
		t.Fatalf("a static list got a folder: %s %v", list["evidence_dir"], err)
	}
}

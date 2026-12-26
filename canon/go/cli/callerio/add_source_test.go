package callerio

import (
	"archive/tar"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/schema"
)

func addGrammar(t *testing.T) *schema.Grammar {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	grammar := cat.Parser("app add")
	if grammar == nil {
		t.Fatal("no add grammar")
	}
	return grammar
}

// `frostline app list` prints the path of an added app: the refusal names the launch, with the app's name as one word of a shell.
func TestAnAddOfAnAddedAppNamesItsLaunch(t *testing.T) {
	err := refuseMissing(addArgs(t, map[string]any{"source": namespaceApps + "mia/My $(id) App.app"}))
	if err == nil || !strings.Contains(err.Error(), "`frostline up 'My $(id) App'`") {
		t.Fatalf("refusal %v", err)
	}
}

func addArgs(t *testing.T, fields map[string]any) schema.RawArgs {
	t.Helper()
	args := schema.RawArgs{}
	for k, v := range fields {
		raw, err := json.Marshal(v)
		if err != nil {
			t.Fatal(err)
		}
		args[k] = raw
	}
	return args
}

func writeApp(t *testing.T, dir string, files map[string]os.FileMode) string {
	t.Helper()
	app := filepath.Join(dir, "Demo.app")
	for name, mode := range files {
		path := filepath.Join(app, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil { //nolint:gosec // a test fixture
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("x"+name), mode); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(path, mode); err != nil {
			t.Fatal(err)
		}
	}
	return app
}

func TestAddRefusesANameBeforeItLooksAtTheSource(t *testing.T) {
	grammar := addGrammar(t)
	for name, want := range map[string]string{
		strings.Repeat("a", 201):         "app alias allows at most 200 characters (got 201)",
		strings.Repeat("m", 65) + "/App": "member name allows at most 64 characters (got 65)",
		strings.Repeat("é", 117):         "app alias allows at most 232 filename bytes (got 234)",
	} {
		_, err := Prepare(t.Context(), grammar, addArgs(t, map[string]any{"source": "/nonexistent/Fixture.app", "name": name}), "", true)
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("name %.12q: %v, want %q", name, err, want)
		}
	}
}

func TestAddRefusesAnOwnerOnlyFileInsteadOfLeavingItOut(t *testing.T) {
	grammar := addGrammar(t)
	app := writeApp(t, t.TempDir(), map[string]os.FileMode{"Info.plist": 0o644, "Demo": 0o755, "Secret": 0o600})
	_, err := Prepare(t.Context(), grammar, addArgs(t, map[string]any{"source": app}), "", true)
	if err == nil || !strings.Contains(err.Error(), "The input contains a special or owner-only file: Demo.app/Secret") {
		t.Fatalf("a team add: %v", err)
	}
	solo, err := Prepare(t.Context(), grammar, addArgs(t, map[string]any{"source": app}), "", false)
	if err != nil {
		t.Fatalf("on a box with no team the file is the caller's own: %v", err)
	}
	solo.Close()
	// every other verb still leaves such a file out, as before
	up := schema.Grammar{Prog: "frostline up", Arguments: []*schema.Argument{{Name: "app", IOKind: schema.AppOrPath}}}
	plain, err := Prepare(t.Context(), &up, addArgs(t, map[string]any{"app": app}), "", true)
	if err != nil {
		t.Fatalf("up leaves it out: %v", err)
	}
	plain.Close()
}

func TestAddSendsAFolderAsATarAndAnArchiveAsAFile(t *testing.T) {
	grammar := addGrammar(t)
	dir := t.TempDir()
	app := writeApp(t, dir, map[string]os.FileMode{"Info.plist": 0o644, "Demo": 0o755})
	args := addArgs(t, map[string]any{"source": app})
	tr, err := Prepare(t.Context(), grammar, args, "", true)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 1 || tr.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInDir}) {
		t.Fatalf("a folder: %+v", tr.Specs)
	}
	var names []string
	reader := tar.NewReader(tr.Files[0])
	for {
		head, nextErr := reader.Next()
		if nextErr == io.EOF {
			break
		}
		if nextErr != nil {
			t.Fatal(nextErr)
		}
		names = append(names, head.Name)
	}
	if strings.Join(names, ",") != "Demo,Info.plist" {
		t.Fatalf("the tar holds %v", names)
	}
	var sig string
	if json.Unmarshal(args["source_sig"], &sig) != nil || !strings.HasPrefix(sig, "tree:") || len(sig) != len("tree:")+32 {
		t.Fatalf("source_sig %s", args["source_sig"])
	}
	if again := SourceSig(app); again != sig {
		t.Fatalf("a signature changes between two looks: %s then %s", sig, again)
	}
	archive := filepath.Join(dir, "Demo.tar.gz")
	if err = os.WriteFile(archive, []byte("not really a tarball"), 0o644); err != nil { //nolint:gosec // a test fixture
		t.Fatal(err)
	}
	archiveArgs := addArgs(t, map[string]any{"source": archive})
	tf, err := Prepare(t.Context(), grammar, archiveArgs, "", true)
	if err != nil {
		t.Fatal(err)
	}
	defer tf.Close()
	if len(tf.Specs) != 1 || tf.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInFile}) || tf.Files[0] == nil {
		t.Fatalf("an archive: %+v", tf.Specs)
	}
	if got := SourceSig(archive); !strings.HasPrefix(got, "file:") || string(archiveArgs["source_sig"]) != `"`+got+`"` {
		t.Fatalf("archive signature %q, args %s", got, archiveArgs["source_sig"])
	}
}

func TestAddSendsNoSignatureWhenAskedToCopyAgain(t *testing.T) {
	app := writeApp(t, t.TempDir(), map[string]os.FileMode{"Info.plist": 0o644, "Demo": 0o755})
	args := addArgs(t, map[string]any{"source": app, "force": true})
	tr, err := Prepare(t.Context(), addGrammar(t), args, "", true)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if _, ok := args["source_sig"]; ok {
		t.Fatalf("--force sent %s", args["source_sig"])
	}
}

func TestASourceSignatureNamesAFolderOfOneAppByTheAppAndChangesWithAFile(t *testing.T) {
	dir := t.TempDir()
	app := writeApp(t, dir, map[string]os.FileMode{"Info.plist": 0o644})
	first := SourceSig(app)
	if outer := SourceSig(dir); outer != first {
		t.Fatalf("a folder holding the one app signs as the app: %s vs %s", outer, first)
	}
	if err := os.WriteFile(filepath.Join(app, "Info.plist"), []byte("longer than before"), 0o644); err != nil { //nolint:gosec // a test fixture
		t.Fatal(err)
	}
	if SourceSig(app) == first {
		t.Fatal("a changed file kept the signature")
	}
	if SourceSig(filepath.Join(dir, "absent")) != "" {
		t.Fatal("a source that is not there has a signature")
	}
}

func TestAddRefusesALinkThatLeavesTheBundleInStocksWords(t *testing.T) {
	app := writeApp(t, t.TempDir(), map[string]os.FileMode{"Info.plist": 0o644})
	if err := os.Symlink("../../../etc/passwd", filepath.Join(app, "Out")); err != nil {
		t.Fatal(err)
	}
	_, err := Prepare(t.Context(), addGrammar(t), addArgs(t, map[string]any{"source": app}), "", true)
	if err == nil || err.Error() != "The bundle link Demo.app/Out must stay inside the app." {
		t.Fatalf("got %v", err)
	}
}

// A path that holds nothing is refused here, with the path it meant: the service has no folder for it and could only say
// that a slot is invalid.
func TestUpRefusesARelativeAppPathThatIsNotThere(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, field := range []string{"app", "target"} {
		_, err := Prepare(t.Context(), cat.Parser("up"), addArgs(t, map[string]any{field: "./Missing.app"}), "", false)
		if err == nil || !strings.Contains(err.Error(), "no app folder at /") {
			t.Fatalf("%s: %v", field, err)
		}
	}
	if _, err := Prepare(t.Context(), cat.Parser("up"), addArgs(t, map[string]any{"target": "IceCubes"}), "", false); err != nil {
		t.Fatalf("a name must pass: %v", err)
	}
}

// The path `frostline app list` prints is not a file the caller can add: the refusal says to launch the app by its name.
func TestAddOfARegistryPathSaysItNeedsNoAdd(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	_, err = Prepare(t.Context(), cat.Parser("app add"), addArgs(t, map[string]any{"source": "/var/lib/frostline/apps/alice/Gone.app"}), "", false)
	if err == nil || !strings.Contains(err.Error(), "needs no add") || !strings.Contains(err.Error(), "frostline up Gone") {
		t.Fatal(err)
	}
}

// A folder of the app's name in this folder, holding no app (a React Native project beside its build), leaves the word a name:
// the action's `frostline up MyApp` ran in a checkout with a MyApp project folder and sent that folder as the app.
func TestABareNameBesideAFolderOfThatNameIsTheName(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	t.Chdir(dir)
	if err = os.MkdirAll(filepath.Join(dir, "MyApp", "src"), 0o750); err != nil {
		t.Fatal(err)
	}
	prepared, err := Prepare(t.Context(), cat.Parser("up"), addArgs(t, map[string]any{"target": "MyApp"}), "", false)
	if err != nil || len(prepared.Files) != 0 {
		t.Fatalf("a project folder named like the app was sent as the app: %+v %v", prepared, err)
	}
	prepared.Close()
	if err = os.WriteFile(filepath.Join(dir, "MyApp", "Info.plist"), []byte("<plist/>"), 0o600); err != nil {
		t.Fatal(err)
	}
	if prepared, err = Prepare(t.Context(), cat.Parser("up"), addArgs(t, map[string]any{"target": "MyApp"}), "", false); err == nil && len(prepared.Files) == 0 {
		t.Fatal("an app folder named by a bare word is still the app folder")
	}
	if prepared != nil {
		prepared.Close()
	}
}

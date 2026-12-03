package callerio_test

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/schema"
)

func pushTransfer(t *testing.T, stdin io.Reader, args schema.RawArgs) (*callerio.Transfer, error) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	return callerio.Prepare(callerio.WithStdin(t.Context(), stdin), cat.Parser("state push"), args, "", true)
}

func quote(t *testing.T, s string) json.RawMessage {
	t.Helper()
	raw, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func tarNames(t *testing.T, f *os.File) map[string]string {
	t.Helper()
	out := map[string]string{}
	r := tar.NewReader(f)
	for {
		h, err := r.Next()
		if errors.Is(err, io.EOF) {
			return out
		}
		if err != nil {
			t.Fatal(err)
		}
		body, _ := io.ReadAll(r)
		out[h.Name] = string(body)
	}
}

func TestAPushSourceThatIsAFileIsSentAsAFileSlot(t *testing.T) {
	file := filepath.Join(t.TempDir(), "vault.kdbx")
	if err := os.WriteFile(file, []byte("secret"), 0o600); err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, file)}
	tr, err := pushTransfer(t, nil, args)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 1 || tr.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInFile}) {
		t.Fatalf("specs %+v", tr.Specs)
	}
	if body, _ := io.ReadAll(tr.Files[0]); string(body) != "secret" {
		t.Fatalf("slot holds %q", body)
	}
	if string(args["app"]) != `"Probe"` {
		t.Fatalf("a registered name was rewritten: %s", args["app"])
	}
}

func TestAPushSourceThatIsAFolderIsSentAsATarOfWhatIsInItWithoutLinksOrAppleDouble(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "photos")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(filepath.Join(dir, "sub"), 0o750))
	must(os.WriteFile(filepath.Join(dir, "a.jpg"), []byte("a"), 0o600))
	must(os.WriteFile(filepath.Join(dir, "sub", "b.jpg"), []byte("b"), 0o600))
	must(os.WriteFile(filepath.Join(dir, "._a.jpg"), []byte("apple"), 0o600))
	must(os.Symlink("/etc/passwd", filepath.Join(dir, "link")))
	args := schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, dir)}
	tr, err := pushTransfer(t, nil, args)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 1 || tr.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInDir}) {
		t.Fatalf("specs %+v", tr.Specs)
	}
	got := tarNames(t, tr.Files[0])
	if len(got) != 3 || got["a.jpg"] != "a" || got["sub/b.jpg"] != "b" || got["sub/"] != "" {
		t.Fatalf("archive holds %v", got)
	}
}

func TestAPushSourceOfDashReadsAStdinTarIntoTheDescriptorOfASlotAndRefusesMoreThanTheLimit(t *testing.T) {
	args := schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, "-")}
	tr, err := pushTransfer(t, strings.NewReader("a tar, as far as the front can tell"), args)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 1 || tr.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInDir}) || string(args["source"]) != `"-"` {
		t.Fatalf("specs %+v, source %s", tr.Specs, args["source"])
	}
	if body, _ := io.ReadAll(tr.Files[0]); string(body) != "a tar, as far as the front can tell" {
		t.Fatalf("slot holds %q", body)
	}
	if _, err = pushTransfer(t, nil, schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, "-")}); err == nil {
		t.Fatal("a dash with no standard input was accepted")
	}
	if _, err = pushTransfer(t, io.LimitReader(zeros{}, 64<<20+1), schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, "-")}); err == nil {
		t.Fatal("more than 64 MiB on standard input was accepted")
	}
}

type zeros struct{}

func (zeros) Read(p []byte) (int, error) { clear(p); return len(p), nil }

func TestAPushSourceThatIsNotThereIsRefusedInTheCallersWords(t *testing.T) {
	args := schema.RawArgs{"app": quote(t, "Probe"), "source": quote(t, filepath.Join(t.TempDir(), "absent"))}
	if _, err := pushTransfer(t, nil, args); err == nil || !strings.Contains(err.Error(), "no file or folder at") {
		t.Fatalf("got %v", err)
	}
}

func TestAnAppGivenByItsFolderSendsOnlyItsInfoPlistAfterTheSource(t *testing.T) {
	root := t.TempDir()
	app := filepath.Join(root, "Foo.app")
	if err := os.MkdirAll(app, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "Info.plist"), []byte("plist"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "Foo"), []byte("binary"), 0o600); err != nil {
		t.Fatal(err)
	}
	source := filepath.Join(root, "f")
	if err := os.WriteFile(source, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{"app": quote(t, app), "source": quote(t, source)}
	tr, err := pushTransfer(t, nil, args)
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 2 || tr.Specs[0].Name != "source" || tr.Specs[1] != (wire.FDSpec{Name: "app", Kind: wire.FDInFile}) {
		t.Fatalf("specs %+v", tr.Specs)
	}
	if body, _ := io.ReadAll(tr.Files[1]); string(body) != "plist" {
		t.Fatalf("the app slot holds %q", body)
	}
	if string(args["app"]) != string(quote(t, app)) {
		t.Fatalf("the app path changed: %s", args["app"])
	}
	// an app folder with no Info.plist is refused here, not left to the service
	if err = os.Remove(filepath.Join(app, "Info.plist")); err != nil {
		t.Fatal(err)
	}
	if _, err = pushTransfer(t, nil, schema.RawArgs{"app": quote(t, app), "source": quote(t, source)}); err == nil || !strings.Contains(err.Error(), "cannot read the bundle id") {
		t.Fatalf("got %v", err)
	}
}

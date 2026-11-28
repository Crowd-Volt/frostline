package rn

import (
	"bytes"
	"context"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestSpliceChecksAssetsRelativeToAppRoot(t *testing.T) {
	scratch := t.TempDir()
	shell, export := filepath.Join(scratch, "Shell.app"), filepath.Join(scratch, "export")
	const relative = "assets/assets/merch"
	ptWriteFile(t, filepath.Join(shell, relative, "existing.png"), "")
	ptWriteFile(t, filepath.Join(export, relative, "new.png"), "")
	got, err := pushSpliceLayout(shell, export, "assets")
	if err != nil || len(got) != 1 || got[0] != relative+"/new.png" {
		t.Fatalf("splice = %v, %v", got, err)
	}
	ptWriteFile(t, filepath.Join(export, "assets", relative, "wrong.png"), "")
	if _, err := pushSpliceLayout(shell, export, "assets"); err == nil || !strings.Contains(err.Error(), "has no matching directory") {
		t.Fatalf("a misplaced export must be refused, got %v", err)
	}
}

func TestSpliceResolvesSymlinkedShellPrefix(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	shell, assets := filepath.Join(root, "private", "Demo.app"), filepath.Join(root, "export")
	ptWriteFile(t, filepath.Join(shell, "assets", "file.png"), "")
	ptWriteFile(t, filepath.Join(assets, "assets", "file.png"), "")
	ptMust(t, os.Symlink(filepath.Join(root, "private"), filepath.Join(root, "var")))
	got, err := pushSpliceLayout(filepath.Join(root, "var", "Demo.app"), assets, "assets")
	if err != nil || len(got) != 1 || got[0] != "assets/file.png" {
		t.Fatalf("splice = %v, %v", got, err)
	}
}

func TestSpliceRefusals(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	shell, export := root+"/Shell.app", root+"/export"
	got, err := pushSpliceLayout(shell, export, "assets")
	if err != nil || got != nil {
		t.Fatalf("an empty export splices nothing: %v %v", got, err)
	}
	ptWriteFile(t, export+"/assets/a.png", "")
	_, err = pushSpliceLayout(shell, export, "assets")
	ptWantError(t, err, "shell has no embedded asset directory at assets")
	ptMust(t, os.MkdirAll(shell+"/assets", 0o700))
	_, err = pushSpliceLayout(shell, export, "assets")
	ptWantError(t, err, "shell has no embedded asset files at assets")
	ptWriteFile(t, shell+"/assets/old.png", "")
	ptMust(t, os.Symlink("/etc/passwd", export+"/assets/link.png"))
	_, err = pushSpliceLayout(shell, export, "assets")
	ptWantError(t, err, "export contains a link at assets/link.png")
	ptMust(t, os.Remove(export+"/assets/link.png"))
	// an export file whose shell counterpart is a link
	ptMust(t, os.Symlink(root+"/elsewhere", shell+"/assets/a.png"))
	_, err = pushSpliceLayout(shell, export, "assets")
	ptWantError(t, err, "export asset would overwrite an incompatible shell entry at assets/a.png")
	ptMust(t, os.Remove(shell+"/assets/a.png"))
	got, err = pushSpliceLayout(shell, export, "assets")
	if err != nil || len(got) != 1 || got[0] != "assets/a.png" {
		t.Fatalf("splice = %v, %v", got, err)
	}
}

func TestSpliceOrdersByPathComponents(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	shell, export := root+"/Shell.app", root+"/export"
	for _, rel := range []string{"assets/a/x.png", "assets/a.b/x.png", "assets/a/b/x.png"} {
		ptWriteFile(t, shell+"/"+rel, "")
		ptWriteFile(t, export+"/"+rel, "")
	}
	got, err := pushSpliceLayout(shell, export, "assets")
	if err != nil {
		t.Fatal(err)
	}
	// Python sorts Path objects by their components: a/b/x.png < a/x.png < a.b/x.png
	want := []string{"assets/a/b/x.png", "assets/a/x.png", "assets/a.b/x.png"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("order %v, want %v", got, want)
	}
}

func TestMachoModesRestoredOnlyForMachoImages(t *testing.T) {
	app := t.TempDir() + "/Demo.app"
	files := map[string]string{
		"thin":          "\xcf\xfa\xed\xfe....",
		"fat":           "\xca\xfe\xba\xbe....",
		"Frameworks/F":  "\xfe\xed\xfa\xcf....",
		"data.txt":      "text",
		"short":         "\xcf",
		"already":       "\xcf\xfa\xed\xfe....",
		"main.jsbundle": "\xc6\x1f\xbc\x03",
	}
	for rel, content := range files {
		ptWriteFile(t, filepath.Join(app, rel), content)
		ptChmod(t, filepath.Join(app, rel), 0o640)
	}
	ptChmod(t, filepath.Join(app, "already"), 0o700)
	ptMust(t, os.Symlink("thin", filepath.Join(app, "link")))
	if err := pushRestoreMachoModes(app); err != nil {
		t.Fatal(err)
	}
	modes := map[string]os.FileMode{"thin": 0o755, "fat": 0o755, "Frameworks/F": 0o755, "data.txt": 0o640, "short": 0o640, "already": 0o700, "main.jsbundle": 0o640}
	for rel, want := range modes {
		info, err := os.Stat(filepath.Join(app, rel))
		if err != nil {
			t.Fatal(err)
		}
		if info.Mode().Perm() != want {
			t.Errorf("%s mode %o, want %o", rel, info.Mode().Perm(), want)
		}
	}
}

func TestMachoProtectedShellFilesSeeNativeChangesOnly(t *testing.T) {
	app := t.TempDir() + "/Demo.app"
	ptWriteFile(t, app+"/Demo", "\xcf\xfa\xed\xfe binary")
	ptWriteFile(t, app+"/Info.plist", "plist")
	ptWriteFile(t, app+"/_CodeSignature/CodeResources", "sig")
	ptWriteFile(t, app+"/main.jsbundle", "js")
	ptWriteFile(t, app+"/assets/a.png", "png")
	ptMust(t, os.Symlink("Demo", app+"/alias"))
	ptChmod(t, app+"/Demo", 0o755)
	before, err := pushProtectedShellFiles(app)
	if err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{"Demo", "Info.plist", "_CodeSignature", "_CodeSignature/CodeResources", "alias"} {
		if _, ok := before[rel]; !ok {
			t.Errorf("%s is not protected", rel)
		}
	}
	for _, rel := range []string{"main.jsbundle", "assets", "assets/a.png"} {
		if _, ok := before[rel]; ok {
			t.Errorf("%s must not be protected", rel)
		}
	}
	if before["alias"].link != "Demo" {
		t.Errorf("alias target %q", before["alias"].link)
	}
	ptWriteFile(t, app+"/main.jsbundle", "new js")
	ptWriteFile(t, app+"/assets/b.png", "png")
	same, err := pushProtectedShellFiles(app)
	if err != nil || !pushProtectedEqual(before, same) {
		t.Fatalf("a JS-only change must keep the protected set equal (%v)", err)
	}
	ptChmod(t, app+"/Demo", 0o644)
	if after, _ := pushProtectedShellFiles(app); pushProtectedEqual(before, after) {
		t.Fatal("dropping an execute bit went unnoticed")
	}
	ptChmod(t, app+"/Demo", 0o755)
	ptWriteFile(t, app+"/_CodeSignature/CodeResources", "tampered")
	ptChmod(t, app+"/Demo", 0o755)
	if after, _ := pushProtectedShellFiles(app); pushProtectedEqual(before, after) {
		t.Fatal("a changed signature file went unnoticed")
	}
}

func TestEmbedBundlePlainShellKeepsTheBundle(t *testing.T) {
	dir := t.TempDir()
	ptWriteFile(t, dir+"/shell-bundle", "plain js")
	ptWriteFile(t, dir+"/bundle", "new js")
	got, err := pushEmbedBundle(context.Background(), dir+"/bundle", dir+"/shell-bundle", "", dir, os.Environ(), io.Discard, io.Discard)
	if err != nil || got != dir+"/bundle" {
		t.Fatalf("embed = %q, %v", got, err)
	}
}

func TestEmbedBundleCompilesWhenTheShellEmbedsHermes(t *testing.T) {
	dir := t.TempDir()
	header := "\xc6\x1f\xbc\x03\xc1\x03\x19\x1f`\x00\x00\x00"
	ptWriteFile(t, dir+"/shell-bundle", header+"original")
	ptWriteFile(t, dir+"/bundle", "plain js")
	ptWriteFile(t, dir+"/out.hbc", header+"compiled")
	hermesc := ptWriteScript(t, dir, "hermesc", `while [ $# -gt 0 ]; do [ "$1" = -out ] && out=$2; shift; done
cp "$HBC_SOURCE" "$out"
`)
	t.Setenv("HBC_SOURCE", dir+"/out.hbc")
	run := func(compiler string) (string, error) {
		return pushEmbedBundle(context.Background(), dir+"/bundle", dir+"/shell-bundle", compiler, dir, os.Environ(), io.Discard, io.Discard)
	}
	got, err := run(hermesc)
	if err != nil || got != dir+"/bundle.hbc" || ptReadScratch(t, got) != header+"compiled" {
		t.Fatalf("embed = %q, %v", got, err)
	}
	if _, err := run(""); err == nil || err.Error() != "this shell embeds Hermes bytecode; pass the matching compiler with --hermesc" {
		t.Fatalf("no compiler: %v", err)
	}
	ptWriteFile(t, dir+"/out.hbc", "\xc6\x1f\xbc\x03\xc1\x03\x19\x1f`\x00\x00\x01compiled")
	if _, err := run(hermesc); err == nil || err.Error() != "exported Hermes bytecode version does not match the shell" {
		t.Fatalf("version mismatch: %v", err)
	}
	// a bundle the exporter already compiled needs no compiler
	ptWriteFile(t, dir+"/bundle", header+"already")
	if got, err := run(""); err != nil || got != dir+"/bundle" {
		t.Fatalf("precompiled embed = %q, %v", got, err)
	}
}

func TestEmbedBundleFindsTheCompilerInReactNative(t *testing.T) {
	dir := t.TempDir()
	header := "\xc6\x1f\xbc\x03\xc1\x03\x19\x1f`\x00\x00\x00"
	ptWriteFile(t, dir+"/shell-bundle", header)
	ptWriteFile(t, dir+"/bundle", "plain js")
	ptWriteFile(t, dir+"/out.hbc", header+"x")
	t.Setenv("HBC_SOURCE", dir+"/out.hbc")
	body := `while [ $# -gt 0 ]; do [ "$1" = -out ] && out=$2; shift; done
cp "$HBC_SOURCE" "$out"
`
	root := dir + "/node_modules/react-native/sdks/hermesc"
	for _, platform := range []string{"osx-bin", "linux64-bin", "win64-bin"} {
		ptWriteScript(t, root+"/"+platform, "hermesc", body)
	}
	got, err := pushEmbedBundle(context.Background(), dir+"/bundle", dir+"/shell-bundle", "", dir, os.Environ(), io.Discard, io.Discard)
	if err != nil || !bytes.HasSuffix([]byte(got), []byte("/bundle.hbc")) {
		t.Fatalf("embed = %q, %v", got, err)
	}
	if want := pushBundledHermesc(dir); !strings.HasSuffix(want, "-bin/hermesc") {
		t.Fatalf("bundled compiler %q", want)
	}
}

func TestEmbedBundleReportsAFailingCompiler(t *testing.T) {
	dir := t.TempDir()
	header := "\xc6\x1f\xbc\x03\xc1\x03\x19\x1f`\x00\x00\x00"
	ptWriteFile(t, dir+"/shell-bundle", header)
	ptWriteFile(t, dir+"/bundle", "plain js")
	hermesc := ptWriteScript(t, dir, "hermesc", "exit 3\n")
	_, err := pushEmbedBundle(context.Background(), dir+"/bundle", dir+"/shell-bundle", hermesc, dir, os.Environ(), io.Discard, io.Discard)
	want := "Command '['" + hermesc + "', '-emit-binary', '-O', '-out', '" + dir + "/bundle.hbc', '" + dir + "/bundle']' returned non-zero exit status 3."
	if err == nil || err.Error() != want {
		t.Fatalf("error %v, want %s", err, want)
	}
}

package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/lifecycle"
)

func webGLBox(t *testing.T) (WebGLApps, string) {
	t.Helper()
	state := t.TempDir()
	agent := filepath.Join(state, "frostline-agent")
	if err := os.Mkdir(agent, 0o700); err != nil {
		t.Fatal(err)
	}
	return WebGLApps{State: state, UID: uint32(os.Getuid())}, filepath.Join(agent, "webgl-apps") //nolint:gosec // a test's own uid
}

func TestAWebGLAppIsFiledUnderItsBundleID(t *testing.T) {
	apps, folder := webGLBox(t)
	for range 2 {
		if takes, err := apps.AskedForWebGL(t.Context(), "com.example.Tee-1_a"); err != nil || !takes {
			t.Fatal(takes, err)
		}
	}
	if _, err := os.Stat(filepath.Join(folder, "com.example.Tee-1_a")); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"", ".", "..", "../x", "a/b", "-a", strings.Repeat("a", 300)} {
		if _, err := apps.AskedForWebGL(t.Context(), bad); err == nil {
			t.Fatalf("%q was filed", bad)
		}
	}
	if got, err := os.ReadDir(folder); err != nil || len(got) != 1 {
		t.Fatalf("the folder holds %v %v", got, err)
	}
}

// SEC-2147 N1: a link planted on the way is refused, and a filed name that is a link is neither followed nor cut.
func TestAWebGLFilingFollowsNoLink(t *testing.T) {
	apps, folder := webGLBox(t)
	elsewhere := t.TempDir()
	victim := filepath.Join(elsewhere, "authorized_keys")
	if err := os.WriteFile(victim, []byte("kept"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, folder); err != nil {
		t.Fatal(err)
	}
	if _, err := apps.AskedForWebGL(t.Context(), "authorized_keys"); err == nil {
		t.Fatal("a linked folder was written into")
	}
	if err := os.Remove(folder); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(victim, filepath.Join(folder, "com.example.a")); err != nil {
		t.Fatal(err)
	}
	if _, err := apps.AskedForWebGL(t.Context(), "com.example.a"); err == nil {
		t.Fatal("a linked row was followed")
	}
	if got, found := apps.WebGLSetting("com.example.a"); found {
		t.Fatalf("a linked row was read: %v", got)
	}
	if err := apps.SetWebGL("com.example.a", false); err != nil { // the link itself is replaced
		t.Fatal(err)
	}
	if got, err := os.ReadFile(victim); err != nil || string(got) != "kept" { //nolint:gosec // a test file
		t.Fatalf("the link's target holds %q %v", got, err)
	}
	if info, err := os.Lstat(filepath.Join(folder, "com.example.a")); err != nil || !info.Mode().IsRegular() {
		t.Fatalf("the row is %v %v", info, err)
	}
}

func TestTheSavedSettingOutlivesARequest(t *testing.T) {
	apps, folder := webGLBox(t)
	const id = "com.example.a"
	expect := func(want lifecycle.WebGLSetting, found bool) {
		t.Helper()
		if got, ok := apps.WebGLSetting(id); ok != found || got != want {
			t.Fatalf("the setting is %+v %v, want %+v %v", got, ok, want, found)
		}
	}
	asked := func(want bool) {
		t.Helper()
		if takes, err := apps.AskedForWebGL(t.Context(), id); err != nil || takes != want {
			t.Fatalf("takes=%v %v, want %v", takes, err, want)
		}
	}
	expect(lifecycle.WebGLSetting{}, false)
	asked(true)
	expect(lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLLearned}, true)
	if err := apps.SetWebGL(id, false); err != nil {
		t.Fatal(err)
	}
	asked(false)
	expect(lifecycle.WebGLSetting{By: lifecycle.WebGLSet}, true)
	if err := apps.SetWebGL(id, true); err != nil {
		t.Fatal(err)
	}
	asked(true)
	expect(lifecycle.WebGLSetting{On: true, By: lifecycle.WebGLSet}, true)
	if got, err := os.ReadDir(folder); err != nil || len(got) != 1 {
		t.Fatalf("the folder holds %v %v", got, err)
	}
	if err := os.WriteFile(filepath.Join(folder, id), []byte("maybe"), 0o600); err != nil {
		t.Fatal(err)
	}
	expect(lifecycle.WebGLSetting{}, false)
}

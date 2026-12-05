package hostfacts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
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
		if err := apps.AskedForWebGL(t.Context(), "com.example.Tee-1_a"); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := os.Stat(filepath.Join(folder, "com.example.Tee-1_a")); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"", ".", "..", "../x", "a/b", "-a", strings.Repeat("a", 300)} {
		if err := apps.AskedForWebGL(t.Context(), bad); err == nil {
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
	if err := apps.AskedForWebGL(t.Context(), "authorized_keys"); err == nil {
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
	if err := apps.AskedForWebGL(t.Context(), "com.example.a"); err == nil {
		t.Fatal("a linked row was followed")
	}
	if got, err := os.ReadFile(victim); err != nil || string(got) != "kept" { //nolint:gosec // a test file
		t.Fatalf("the link's target holds %q %v", got, err)
	}
}

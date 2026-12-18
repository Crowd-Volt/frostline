package devicehub

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestTheTokenIsMintedOnceIntoAPrivateFile(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "frostline", "device-hub")
	token, path, err := loadToken(dir, false)
	if err != nil || !tokenPattern.MatchString(token) || path != filepath.Join(dir, "token") {
		t.Fatalf("%q %q %v", token, path, err)
	}
	for name, want := range map[string]os.FileMode{dir: 0o700, path: 0o600} {
		if info, serr := os.Stat(name); serr != nil || info.Mode().Perm() != want {
			t.Fatalf("%s: %v %v", name, info.Mode(), serr)
		}
	}
	again, _, err := loadToken(dir, false)
	if err != nil || again != token {
		t.Fatalf("a second start minted a new token: %v", err)
	}
	rotated, _, err := loadToken(dir, true)
	if err != nil || rotated == token || !tokenPattern.MatchString(rotated) {
		t.Fatalf("--new-token kept the token: %v", err)
	}
	entries, _ := os.ReadDir(dir)
	if len(entries) != 1 {
		t.Fatalf("the folder holds %d files", len(entries))
	}
}

func TestATokenOthersCouldReadIsRefused(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0o700); err != nil { //nolint:gosec // a folder, as the hub makes it
		t.Fatal(err)
	}
	path := filepath.Join(dir, "token")
	if err := os.WriteFile(path, []byte(strings.Repeat("a", 64)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if token, _, err := loadToken(dir, false); err != nil || token != strings.Repeat("a", 64) {
		t.Fatalf("a good token: %q %v", token, err)
	}
	if err := os.Chmod(path, 0o644); err != nil { //nolint:gosec // the refused case
		t.Fatal(err)
	}
	if _, _, err := loadToken(dir, false); err == nil || !strings.Contains(err.Error(), "--new-token") {
		t.Fatalf("a 0644 token: %v", err)
	}
	if err := os.WriteFile(path, []byte("short\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := loadToken(dir, false); err == nil {
		t.Fatal("a file that holds no token was taken")
	}
	_ = os.Remove(path)
	target := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(target, []byte(strings.Repeat("b", 64)), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	if _, _, err := loadToken(dir, false); err == nil {
		t.Fatal("a link was followed")
	}
	if err := os.Chmod(dir, 0o755); err != nil { //nolint:gosec // the refused case
		t.Fatal(err)
	}
	if _, _, err := loadToken(dir, true); err == nil {
		t.Fatal("a folder others can read was used")
	}
}

func TestConfigDir(t *testing.T) {
	env := func(m map[string]string) func(string) string { return func(k string) string { return m[k] } }
	for _, c := range []struct {
		env  map[string]string
		want string
	}{
		{map[string]string{"XDG_CONFIG_HOME": "/x", "HOME": "/h"}, "/x/frostline/device-hub"},
		{map[string]string{"XDG_CONFIG_HOME": "rel", "HOME": "/h"}, "/h/.config/frostline/device-hub"},
		{map[string]string{"HOME": "rel"}, ""},
		{map[string]string{}, ""},
	} {
		if got := ConfigDir(env(c.env)); got != c.want {
			t.Errorf("%v: %q, want %q", c.env, got, c.want)
		}
	}
}

func TestParseArgs(t *testing.T) {
	for _, c := range []struct {
		args    []string
		port    int
		problem bool
	}{
		{nil, DefaultPort, false},
		{[]string{"--port", "0"}, 0, false},
		{[]string{"--port=9000", "--new-token", "--trace"}, 9000, false},
		{[]string{"--port"}, 0, true},
		{[]string{"--port", "70000"}, 0, true},
		{[]string{"--port=x"}, 0, true},
		{[]string{"--host", "0.0.0.0"}, 0, true},
		{[]string{"--token=abc"}, 0, true},
	} {
		o, problem := ParseArgs(c.args)
		if (problem != "") != c.problem || (!c.problem && o.Port != c.port) {
			t.Errorf("%v: port %d, problem %q", c.args, o.Port, problem)
		}
	}
	if o, _ := ParseArgs([]string{"--new-token", "--trace"}); !o.NewToken || !o.Trace {
		t.Fatal("flags not read")
	}
}

func TestATokenThatIsNoRegularFileIsRefusedAtOnce(t *testing.T) {
	dir := t.TempDir()
	if err := os.Chmod(dir, 0o700); err != nil { //nolint:gosec // a folder, as the hub makes it
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "token"), 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		_, _, err := loadToken(dir, false)
		done <- err
	}()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("a FIFO was read as the token")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the hub blocked opening a FIFO named token")
	}
}

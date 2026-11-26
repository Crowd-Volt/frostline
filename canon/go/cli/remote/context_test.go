package remote

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

const pin = "sha256//AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

func newStore(t *testing.T) (*Store, string) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "cfg")
	s, err := OpenStore(dir, true)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.Close)
	return s, filepath.Join(dir, "contexts")
}

func box(name string) *Context {
	return &Context{Name: name, URL: "https://box.example:7401", Pin: pin, Device: "d1"}
}

func TestStoreSaveGetListUseRemove(t *testing.T) {
	s, _ := newStore(t)
	if err := s.Save(box("one"), "tok-1"); err != nil {
		t.Fatal(err)
	}
	if err := s.Save(box("two"), "tok-2"); err != nil {
		t.Fatal(err)
	}
	if cur, err := s.Current(); err != nil || cur != "one" {
		t.Fatalf("the first login becomes current: %q, %v", cur, err)
	}
	r, err := s.Get("two")
	if err != nil || r.Token != "tok-2" || r.URL != "https://box.example:7401" || r.Device != "d1" {
		t.Fatalf("get: %+v, %v", r, err)
	}
	list, cur, err := s.List()
	if err != nil || len(list) != 2 || list[0].Name != "one" || cur != "one" {
		t.Fatalf("list: %+v %q %v", list, cur, err)
	}
	if err = s.Use("two"); err != nil {
		t.Fatal(err)
	}
	if rr, chosen, rerr := s.Resolve(""); rerr != nil || !chosen || rr.Name != "two" {
		t.Fatalf("resolve current: %+v, %v", rr, rerr)
	}
	if rr, chosen, rerr := s.Resolve("one"); rerr != nil || !chosen || rr.Name != "one" {
		t.Fatalf("resolve named: %+v, %v", rr, rerr)
	}
	if err = s.Remove("two"); err != nil {
		t.Fatal(err)
	}
	if cur, _ = s.Current(); cur != "" {
		t.Fatalf("removing the current context left %q", cur)
	}
	if _, chosen, rerr := s.Resolve(""); rerr != nil || chosen {
		t.Fatalf("no current context means local: %v, %v", chosen, rerr)
	}
	if _, err = s.Get("two"); !errors.Is(err, ErrNoContext) {
		t.Fatalf("removed context: %v", err)
	}
	if err = s.Use("two"); !errors.Is(err, ErrNoContext) {
		t.Fatalf("use of a removed context: %v", err)
	}
}

func TestResolveWithoutAStore(t *testing.T) {
	s, err := OpenStore(filepath.Join(t.TempDir(), "absent"), false)
	if err != nil || !s.Empty() {
		t.Fatalf("a directory that is not there is an empty store: %v, %v", s, err)
	}
	defer s.Close()
	if _, chosen, rerr := s.Resolve(""); rerr != nil || chosen {
		t.Fatalf("no store, no name: %v, %v", chosen, rerr)
	}
	if _, _, rerr := s.Resolve("x"); !errors.Is(rerr, ErrNoContext) {
		t.Fatalf("no store, a name: %v", rerr)
	}
	if list, cur, lerr := s.List(); lerr != nil || len(list) != 0 || cur != "" {
		t.Fatalf("list of an empty store: %v %q %v", list, cur, lerr)
	}
	if err = s.Save(box("x"), "t"); !errors.Is(err, ErrContext) {
		t.Fatalf("an empty store saved: %v", err)
	}
}

func TestSaveRefusals(t *testing.T) {
	s, _ := newStore(t)
	for name, tc := range map[string]struct {
		c     *Context
		token string
	}{
		"path-like name":       {&Context{Name: "../x", URL: "https://b:1", Pin: pin}, "t"},
		"dot name":             {&Context{Name: ".hidden", URL: "https://b:1", Pin: pin}, "t"},
		"http":                 {&Context{Name: "x", URL: "http://b:1", Pin: pin}, "t"},
		"no port":              {&Context{Name: "x", URL: "https://b", Pin: pin}, "t"},
		"a path":               {&Context{Name: "x", URL: "https://b:1/v2", Pin: pin}, "t"},
		"userinfo":             {&Context{Name: "x", URL: "https://u:p@b:1", Pin: pin}, "t"},
		"ssh":                  {&Context{Name: "x", URL: "ssh://u@b", Pin: pin}, "t"},
		"bad pin":              {&Context{Name: "x", URL: "https://b:1", Pin: "sha256//short"}, "t"},
		"bad device":           {&Context{Name: "x", URL: "https://b:1", Pin: pin, Device: "a b"}, "t"},
		"token with a space":   {box("x"), "to ken"},
		"empty token":          {box("x"), ""},
		"token with a newline": {box("x"), "a\nb"},
	} {
		if err := s.Save(tc.c, tc.token); !errors.Is(err, ErrContext) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if list, _, err := s.List(); err != nil || len(list) != 0 {
		t.Fatalf("a refused save left %+v, %v", list, err)
	}
}

// A file another account could read, a link, or a FIFO is never read: the token is a credential.
func TestStoreRefusesUnsafeFiles(t *testing.T) {
	s, dir := newStore(t)
	if err := s.Save(box("one"), "tok-1"); err != nil {
		t.Fatal(err)
	}
	token := filepath.Join(dir, "one.token")
	if err := os.Chmod(token, 0o644); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	if _, err := s.Get("one"); !errors.Is(err, ErrContext) || !strings.Contains(err.Error(), "token") {
		t.Fatalf("a world-readable token was read: %v", err)
	}
	if err := os.Chmod(token, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(token, filepath.Join(dir, "real.token")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("real.token", token); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Get("one"); !errors.Is(err, ErrContext) {
		t.Fatalf("a symlinked token was read: %v", err)
	}
	if err := os.Remove(token); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(token, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { _, err := s.Get("one"); done <- err }()
	if err := <-done; !errors.Is(err, ErrContext) {
		t.Fatalf("a FIFO token: %v", err)
	}
}

func TestStoreRefusesALooseDirectory(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "cfg")
	if err := os.MkdirAll(filepath.Join(dir, "contexts"), 0o755); err != nil { //nolint:gosec // G301: the refusal under test
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(dir, "contexts"), 0o755); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	if _, err := OpenStore(dir, true); !errors.Is(err, ErrContext) {
		t.Fatalf("a group-readable contexts directory was opened: %v", err)
	}
}

// A context file with an unknown member, a wrong name or a second value is not read.
func TestStoreRefusesMalformedContextFiles(t *testing.T) {
	s, dir := newStore(t)
	if err := s.Save(box("one"), "tok-1"); err != nil {
		t.Fatal(err)
	}
	for name, body := range map[string]string{
		"unknown member": `{"v":1,"name":"one","url":"https://b:1","pin":"` + pin + `","extra":true}`,
		"wrong name":     `{"v":1,"name":"two","url":"https://b:1","pin":"` + pin + `"}`,
		"duplicate key":  `{"v":1,"name":"one","name":"one","url":"https://b:1","pin":"` + pin + `"}`,
		"wrong version":  `{"v":2,"name":"one","url":"https://b:1","pin":"` + pin + `"}`,
		"not json":       `nope`,
	} {
		if err := os.WriteFile(filepath.Join(dir, "one.json"), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := s.Get("one"); !errors.Is(err, ErrContext) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestConfigDirAndHostName(t *testing.T) {
	env := func(m map[string]string) func(string) string { return func(k string) string { return m[k] } }
	if d, _ := ConfigDir(env(map[string]string{"FROSTLINE_CONFIG": "/x/y/"})); d != "/x/y" {
		t.Errorf("FROSTLINE_CONFIG: %q", d)
	}
	if d, _ := ConfigDir(env(map[string]string{"XDG_CONFIG_HOME": "/xdg"})); d != "/xdg/frostline" {
		t.Errorf("XDG_CONFIG_HOME: %q", d)
	}
	if d, _ := ConfigDir(env(map[string]string{"XDG_CONFIG_HOME": "relative"})); !strings.HasSuffix(d, ".config/frostline") {
		t.Errorf("a relative XDG_CONFIG_HOME was used: %q", d)
	}
	for in, want := range map[string]string{"https://box.example:7401": "box.example", "https://[::1]:7401": "", "nope": ""} {
		if got := HostName(in); got != want {
			t.Errorf("HostName(%q) = %q, want %q", in, got, want)
		}
	}
}

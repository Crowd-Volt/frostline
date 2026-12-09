package remote

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"frostline/render"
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

// 0.1 first laptop install: an invite names the box by its tailnet address, so version said "context 100.64.7.51". The
// name reverse DNS gives the address is used instead; a tunnel's loopback address and an unanswered lookup keep the address.
func TestBoxNameAndDisplayName(t *testing.T) {
	saved := lookupAddr
	t.Cleanup(func() { lookupAddr = saved })
	asked := 0
	lookupAddr = func(_ context.Context, addr string) ([]string, error) {
		asked++
		switch addr {
		case "100.64.7.51":
			return []string{"team-box.tail1234.ts.net."}, nil
		case "100.64.0.9":
			return []string{"-bad-.ts.net."}, nil
		case "100.64.0.10":
			return []string{"Studio-Box.tail1234.ts.net."}, nil
		}
		return nil, errors.New("no PTR")
	}
	for in, want := range map[string]string{
		"https://100.64.7.51:7401": "team-box",
		"https://100.64.0.9:7401":    "100.64.0.9",
		"https://100.64.0.10:7401":   "studio-box", // REV-2429 nit 2: the store on a Mac is case-insensitive
		"https://192.0.2.5:7401":      "192.0.2.5",
		"https://127.0.0.1:7401":     "127.0.0.1",
		"https://box.example:7401":   "box.example",
		"https://[fd7a::1]:7401":     "",
	} {
		if got := BoxName(t.Context(), in); got != want {
			t.Errorf("BoxName(%q) = %q, want %q", in, got, want)
		}
	}
	asked = 0
	if got := DisplayName(t.Context(), &Context{Name: "one", URL: "https://100.64.7.51:7401"}); got != "one" || asked != 0 {
		t.Errorf("a named context: %q (%d lookups)", got, asked)
	}
	if got := DisplayName(t.Context(), &Context{Name: "100.64.7.51", URL: "https://100.64.7.51:7401"}); got != "team-box" {
		t.Errorf("an address-named context: %q", got)
	}
	if got := DisplayName(t.Context(), &Context{Name: "192.0.2.5", URL: "https://192.0.2.5:7401"}); got != "192.0.2.5" {
		t.Errorf("no name: %q", got)
	}
}

// REV-2429 S1: two tailnets can both have a machine named "box". A login that names its context by reverse DNS must not
// replace another box's context of that name: it falls back to the address. A tunnelled address-named context whose lookup
// fails keeps its own name, and a version call that shows no name (JSON, the licence) does no lookup.
func TestDefaultNameNeverTakesAnotherBoxsContext(t *testing.T) {
	saved := lookupAddr
	t.Cleanup(func() { lookupAddr = saved })
	asked := 0
	lookupAddr = func(_ context.Context, addr string) ([]string, error) {
		asked++
		if addr == "100.64.0.1" || addr == "100.64.0.2" {
			return []string{"box.tailnet-" + addr + ".ts.net."}, nil
		}
		return nil, errors.New("no PTR")
	}
	s, _ := newStore(t)
	first, second := "https://100.64.0.1:7401", "https://100.64.0.2:7401"
	if got := s.DefaultName(t.Context(), first); got != "box" {
		t.Fatalf("first: %q", got)
	}
	if err := s.Save(&Context{Name: "box", URL: first, Pin: pin}, "tok"); err != nil {
		t.Fatal(err)
	}
	if got := s.DefaultName(t.Context(), first); got != "box" {
		t.Errorf("the same box again: %q", got)
	}
	if got := s.DefaultName(t.Context(), second); got != "100.64.0.2" {
		t.Errorf("another box named box: %q", got)
	}
	if got := s.DefaultName(t.Context(), "https://Box.Example:7401"); got != "box.example" {
		t.Errorf("a named host: %q", got)
	}
	// REV-2479: on a Mac the store ignores case, so Box.json is box.json. A context named Box by hand (or by #2429's BoxName,
	// which kept the case) is another box's "box"; the same box's Studio-Box keeps that name, which current still names.
	if err := s.Remove("box"); err != nil {
		t.Fatal(err)
	}
	if err := s.Save(&Context{Name: "Box", URL: first, Pin: pin}, "tok"); err != nil {
		t.Fatal(err)
	}
	if got := s.DefaultName(t.Context(), second); got != "100.64.0.2" {
		t.Errorf("another box's Box: %q", got)
	}
	if got := s.DefaultName(t.Context(), first); got != "Box" {
		t.Errorf("the same box's Box: %q", got)
	}
	if got := DisplayName(t.Context(), &Context{Name: "100.64.7.51", URL: "https://127.0.0.1:7401"}); got != "100.64.7.51" {
		t.Errorf("a tunnelled context: %q", got)
	}
	asked = 0
	for _, view := range []render.VersionView{{JSON: true}, {Licence: true}, {JSON: true, Licence: true}} { // REV-2429 nit 1
		if got := <-DisplayNameSoon(t.Context(), &Context{Name: "100.64.0.1", URL: first}, view); got != "100.64.0.1" || asked != 0 {
			t.Errorf("%+v shows no name: %q after %d lookups", view, got, asked)
		}
	}
	if got := <-DisplayNameSoon(t.Context(), &Context{Name: "100.64.0.1", URL: first}, render.VersionView{}); got != "box" {
		t.Errorf("soon: %q", got)
	}
	c := &Context{Name: "box", URL: first}
	if LoginLine(c, "") != "Logged in to box (https://100.64.0.1:7401)." || LoginLine(c, "box") != LoginLine(c, "") ||
		LoginLine(c, "other") != "Logged in to box (https://100.64.0.1:7401). Calls still go to other: frostline context use box switches." {
		t.Errorf("login lines: %q %q", LoginLine(c, ""), LoginLine(c, "other"))
	}
}

package rn

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestParseConfigAcceptsTheStrictSubset(t *testing.T) {
	cfg, err := ParseConfig("# defaults\n---\napp: MyApp   # the build\nmetro: 8082\nforward: [3000, 4000]\nready_label: \"Home screen\"\n")
	if err != nil {
		t.Fatal(err)
	}
	if cfg.App != "MyApp" || cfg.Metro != 8082 || cfg.Ready != "Home screen" || !reflect.DeepEqual(cfg.Forward, []int{3000, 4000}) {
		t.Fatalf("config %+v", cfg)
	}
	block, err := ParseConfig("forward:\n  - 3000\n  - 4000\n")
	if err != nil || !reflect.DeepEqual(block.Forward, []int{3000, 4000}) {
		t.Fatalf("block list %+v, %v", block, err)
	}
	empty, err := ParseConfig("forward: []\n")
	if err != nil || empty.Forward == nil || len(empty.Forward) != 0 || !empty.Has.Forward {
		t.Fatalf("an empty list is a choice: %+v, %v", empty, err)
	}
}

func TestParseConfigRefusesEverythingElseWithTheLine(t *testing.T) {
	cases := map[string]string{
		"app: a\napp: b\n":             "line 2: app appears twice",
		"color: red\n":                 "unknown key color",
		"metro: 80\n":                  "from 1024 to 65535",
		"forward: 3000\n":              "list of ports",
		"- 3000\n":                     "belongs under forward:",
		"app: https://x.example\n":     "URLs are not allowed",
		"app: &anchor\n":               "plain value",
		"app: \"a\\nb\"\n":             "no escapes",
		"app: 'it''s'\n":               "no escapes",
		"\tapp: x\n":                   "not tabs",
		"  app: x\n":                   "without indentation",
		"ready_label: -x\n":            "does not start with -",
		"app: -dash\n":                 "letters, digits",
		"forward:\n  - 3000\n  - 80\n": "line 3",
	}
	for text, want := range cases {
		if _, err := ParseConfig(text); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%q: want %q, got %v", text, want, err)
		}
	}
}

func TestReadConfigFindsTheProjectRootAndChecksTheFile(t *testing.T) {
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, ".git"), 0o700); err != nil {
		t.Fatal(err)
	}
	deep := filepath.Join(root, "a", "b")
	if err := os.MkdirAll(deep, 0o700); err != nil {
		t.Fatal(err)
	}
	if cfg, path, err := ReadConfig(deep); err != nil || path != "" || cfg.anyKey() {
		t.Fatalf("no file: %+v %q %v", cfg, path, err)
	}
	file := filepath.Join(root, ConfigName)
	if err := os.WriteFile(file, []byte("app: MyApp\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if cfg, path, err := ReadConfig(deep); err != nil || path != file || cfg.App != "MyApp" {
		t.Fatalf("file: %+v %q %v", cfg, path, err)
	}
	if err := os.Chmod(file, 0o666); err != nil { //nolint:gosec // the test makes it writable by others
		t.Fatal(err)
	}
	if _, _, err := ReadConfig(deep); err == nil || !strings.Contains(err.Error(), "other accounts cannot write") {
		t.Fatalf("a world-writable file was read: %v", err)
	}
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(root, "elsewhere"), file); err != nil {
		t.Fatal(err)
	}
	if _, _, err := ReadConfig(deep); err == nil {
		t.Fatal("a link was followed")
	}
}

func TestForwardPorts(t *testing.T) {
	got, err := ForwardPorts([]string{"3000,4000", "5000"})
	if err != nil || !reflect.DeepEqual(got, []int{3000, 4000, 5000}) {
		t.Fatalf("%v %v", got, err)
	}
	for _, bad := range []string{"0", "65536", "x", "30 00", "3000,"} {
		if _, err = ForwardPorts([]string{bad}); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

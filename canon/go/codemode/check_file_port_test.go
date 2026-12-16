//go:build linux

package codemode

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

const agentCheckTS = "d.tap({label: \"Notes\"});\nd.wait({label: \"(untitled)\", timeout: 10});\n"

// ownCheck reads path as `frostline run FILE` does: its text, kind and name, or its typed failure as JSON.
func ownCheck(t *testing.T, path string) (text, kind, name, failure string) {
	t.Helper()
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		var record *Record
		text, kind, name, record = ReadOwnCheckFile(surface, path)
		if record != nil {
			failure = record.JSON(JSONStyle{Compact: true})
		}
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatalf("%s blocked the read", path)
	}
	return text, kind, name, failure
}

func writeCheck(t *testing.T, dir, name string, data []byte) string {
	t.Helper()
	path := filepath.Join(dir, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

// Slice A (DESIGN-agent-checks): a check file saved where the agent is runs as itself, by its text; its kind comes from its
// suffix, its name is its base name.
func TestAnOwnCheckFileGivesItsTextKindAndName(t *testing.T) {
	dir := t.TempDir()
	text, kind, name, failure := ownCheck(t, writeCheck(t, dir, "checks/a.ts", []byte(agentCheckTS)))
	if text != agentCheckTS || kind != "ts" || name != "a.ts" || failure != "" {
		t.Fatalf("a.ts = %q %q %q %s", text, kind, name, failure)
	}
	if _, kind, _, _ = ownCheck(t, writeCheck(t, dir, "b.yaml", []byte("appId: x\n---\n- back\n"))); kind != "flow" {
		t.Fatalf("b.yaml kind %q", kind)
	}
	if _, kind, _, _ = ownCheck(t, writeCheck(t, dir, "c.JS", []byte("d.look();"))); kind != "js" {
		t.Fatalf("c.JS kind %q", kind)
	}
}

// Its typed failures name the side and the fix, and a FIFO never blocks the read.
func TestAnOwnCheckFilesFailuresAreTyped(t *testing.T) {
	dir := t.TempDir()
	missing := filepath.Join(dir, "checks", "signin.ts")
	_, _, _, failure := ownCheck(t, missing)
	for _, want := range []string{`"error":"file-not-found"`, `"where":"agent"`, `"path":"` + missing + `"`, "save the check at " + missing + " first"} {
		if !strings.Contains(failure, want) {
			t.Errorf("missing file %s lacks %s", failure, want)
		}
	}
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	_, limit := surface.CheckFiles()
	if err = os.Mkdir(filepath.Join(dir, "dir.ts"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = syscall.Mkfifo(filepath.Join(dir, "pipe.ts"), 0o600); err != nil {
		t.Fatal(err)
	}
	for path, kind := range map[string]string{
		writeCheck(t, dir, "x.py", []byte("print(1)")):                     "file-kind",
		writeCheck(t, dir, "big.ts", []byte(strings.Repeat("x", limit+1))): "file-too-large",
		writeCheck(t, dir, "bin.ts", []byte("\xff\xfe\x00")):               "file-not-text",
		writeCheck(t, dir, "empty.ts", []byte("  \n")):                     "file-not-text",
		filepath.Join(dir, "dir.ts"):                                       "file-not-text",
		filepath.Join(dir, "pipe.ts"):                                      "file-not-text",
	} {
		if _, _, _, failure := ownCheck(t, path); !strings.Contains(failure, `"error":"`+kind+`"`) {
			t.Errorf("%s: %s, want %s", filepath.Base(path), failure, kind)
		}
	}
}

func TestAnOwnCheckFileLinkIsRefusedAndTheRegularFileStillReads(t *testing.T) {
	dir := t.TempDir()
	regular := writeCheck(t, dir, "real.ts", []byte(agentCheckTS))
	link := filepath.Join(dir, "x.ts")
	if err := os.Symlink(regular, link); err != nil {
		t.Fatal(err)
	}
	if _, _, _, failure := ownCheck(t, link); !strings.Contains(failure, `"error":"file-not-text"`) ||
		!strings.Contains(failure, `"message":"`+link+` is not a regular file"`) {
		t.Fatalf("link: %s", failure)
	}
	if text, _, _, failure := ownCheck(t, regular); text != agentCheckTS {
		t.Fatalf("real file: %q %s", text, failure)
	}
}

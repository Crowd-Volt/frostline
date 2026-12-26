//go:build linux

package mcp

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/codemode"
)

// execute({file}) reads a check file by the folders' rule (the one the app tool adds builds by): only inside the folders,
// opened below them, a regular file with one link and no link as its last part, and its refusals tell nothing of what exists
// outside them.
func TestACheckFileIsReadOnlyInsideTheFolders(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	folders, work := checkFolder(t)
	outside := filepath.Dir(work)
	write := func(path, text string) string {
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	good := write(filepath.Join(work, "checks", "login.ts"), "return 1")
	secret := write(filepath.Join(outside, "home", "secret.ts"), "return 'secret'")
	write(filepath.Join(work, ".git", "hooks", "x.ts"), "x")
	if err := os.Symlink(filepath.Dir(secret), filepath.Join(work, "out")); err != nil { // a cloned repo's link out
		t.Fatal(err)
	}
	if err := os.Symlink(good, filepath.Join(work, "inner.ts")); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(secret, filepath.Join(work, "hard.ts")); err != nil {
		t.Fatal(err)
	}
	fifo := filepath.Join(work, "pipe.ts")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	server := &Server{Surface: surface, Folders: folders}
	read := func(path string) (string, string) {
		text, _, _, failure := codemode.ReadCheckFile(server.Surface, server.Folders, path)
		if failure != nil {
			return "", failure.JSON(codemode.JSONStyle{Compact: true})
		}
		return text, ""
	}
	if text, failure := read("checks/login.ts"); text != "return 1" {
		t.Fatalf("inside: %s", failure)
	}
	for path, kind := range map[string]string{
		secret: "file-outside", filepath.Join(outside, "home", "none.ts"): "file-outside", "../home/secret.ts": "file-outside",
		"out/secret.ts": "file-outside", "out/none.ts": "file-outside", ".git/hooks/x.ts": "file-outside",
		"checks/none.ts": "file-not-found", "inner.ts": "file-not-text", "hard.ts": "file-not-text", "pipe.ts": "file-not-text",
	} {
		done := make(chan string, 1)
		go func() { _, failure := read(path); done <- failure }()
		var failure string
		select {
		case failure = <-done:
		case <-time.After(5 * time.Second):
			t.Fatalf("%s blocked the read", path)
		}
		if !strings.Contains(failure, `"error":"`+kind+`"`) || strings.Contains(failure, "secret'") {
			t.Errorf("%s: %s, want %s", path, failure, kind)
		}
		way := "send the check's text as `script`"
		if strings.HasPrefix(path, ".git/") {
			way = "name a file that lies in no such folder"
		}
		if kind == "file-outside" && (strings.Contains(failure, outside+"/home") || !strings.Contains(failure, `"hint":"`+way) || strings.Contains(failure, `"next"`)) {
			t.Errorf("%s: the refusal names what is outside or not first what the agent can do: %s", path, failure)
		}
	}
	// a server with no folders reads nothing
	if _, _, _, failure := codemode.ReadCheckFile(surface, nil, good); failure == nil || failure.Text("error") != "file-outside" {
		t.Fatal("a server with no folders read a file")
	}
}

//go:build linux

package coderun

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// `frostline run FILE` reads its check file where the caller is: the file's script is what runs (one that names d.all asks the
// device list before its first call) and the run carries the file's name.
func TestRunReadsTheCheckFileWhereTheCallerIs(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	check := filepath.Join(t.TempDir(), "signin.ts")
	if err := os.WriteFile(check, []byte("return d.all(() => 1)\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	recorded := &recordingFront{}
	runner := NewRunner(t.TempDir(), "/bin/true", recorded.front, []string{"USER=alice"}, 1000, false)
	var stdout, stderr bytes.Buffer
	runner.Run(t.Context(), &Call{Stdin: strings.NewReader(""), Stdout: &stdout, Stderr: &stderr, Words: []string{check}, JSON: true})
	var result struct {
		Cmd    string `json:"cmd"`
		Error  string `json:"error"`
		Source string `json:"source"`
	}
	if json.Unmarshal(stdout.Bytes(), &result) != nil || result.Cmd != "run" {
		t.Fatalf("result %q %q", stdout.String(), stderr.String())
	}
	if result.Error == "disabled" {
		t.Skip("Code Mode is disabled on this host")
	}
	if result.Source != "signin.ts" || len(recorded.calls) != 1 ||
		!slices.Equal(recorded.calls[0].argv, []string{"_dispatch", "--", "--json", "device", "list"}) {
		t.Fatalf("source %q, inner calls %+v", result.Source, recorded.calls)
	}
}

func TestRunOfAMissingCheckFileIsATypedFailure(t *testing.T) {
	runner := NewRunner(t.TempDir(), "/bin/true", (&recordingFront{}).front, nil, 1000, false)
	var stdout, stderr bytes.Buffer
	code := runner.Run(t.Context(), &Call{Stdin: strings.NewReader(""), Stdout: &stdout, Stderr: &stderr,
		Words: []string{"/nonexistent/frostline-check.ts"}, JSON: true})
	var result struct {
		Cmd   string `json:"cmd"`
		Error string `json:"error"`
	}
	if code != 2 || json.Unmarshal(stdout.Bytes(), &result) != nil || result.Error != "file-not-found" || result.Cmd != "run" {
		t.Fatalf("missing file = %d %q", code, stdout.String())
	}
}

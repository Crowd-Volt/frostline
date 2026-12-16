//go:build linux

package coderun

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// A flow's text runs as one `test flow` call in the run envelope: the text written as the caller's own file (0644, so the
// front can stage it), the run's device and deadline, the result naming the caller's file (never the copy the front staged),
// and the copy gone after the run.
func TestFlowTextRunsAsOneFlowCallInTheRunEnvelope(t *testing.T) {
	type seenCall struct {
		text      string
		argv      []string
		mode      os.FileMode
		remaining time.Duration
	}
	var seen seenCall
	front := func(ctx context.Context, argv, _ []string, _ []byte, stdout io.Writer) int {
		path := argv[slices.Index(argv, "flow")+1]
		data, _ := os.ReadFile(path) //nolint:gosec // the run's own copy
		info, _ := os.Stat(path)
		deadline, _ := ctx.Deadline()
		seen = seenCall{text: string(data), argv: slices.Clone(argv), mode: info.Mode().Perm(), remaining: time.Until(deadline)}
		staged := "/var/tmp/frostline-stage-1000/xab12/" + filepath.Base(filepath.Dir(path)) + "/" + filepath.Base(path) // the front's copy
		reply, _ := json.Marshal(map[string]any{"ok": false, "cmd": "flow", "error": "flow-header-missing", "file": staged,
			"fix": "appId: a.b\n---\n", "message": filepath.Base(path) + " has no header"})
		_, _ = stdout.Write(append(reply, '\n'))
		return 2
	}
	runner := NewRunner(t.TempDir(), "/bin/true", front, []string{"USER=alice"}, 1000, false)
	var stdout, stderr bytes.Buffer
	device := "d2"
	code := runner.Run(t.Context(), &Call{Stdin: strings.NewReader("- back\n"), Stdout: &stdout, Stderr: &stderr, Device: &device,
		Words: []string{"-", "--lang", "flow", "--source=signin.yaml", "--timeout", "30"}, JSON: true})
	var record map[string]any
	if err := json.Unmarshal(stdout.Bytes(), &record); err != nil || code != 2 {
		t.Fatalf("flow = %d %q %q", code, stdout.String(), stderr.String())
	}
	for key, want := range map[string]any{"cmd": "run", "kind": "flow", "source": "signin.yaml", "error": "flow-header-missing",
		"file": "signin.yaml", "fix": "appId: a.b\n---\n", "ok": false} {
		if record[key] != want {
			t.Errorf("%s = %v, want %v (%s)", key, record[key], want, stdout.String())
		}
	}
	if seen.text != "- back\n" || seen.mode != 0o644 || seen.remaining <= 29*time.Second || seen.remaining > 30*time.Second {
		t.Fatalf("the front saw %+v", seen)
	}
	path := seen.argv[len(seen.argv)-2]
	if want := []string{"--device", "d2", "test", "flow", path, "--json"}; !slices.Equal(seen.argv, want) || filepath.Base(path) != "signin.yaml" {
		t.Fatalf("argv %q, want %q", seen.argv, want)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("the copy outlived the run: %v", err)
	}
}

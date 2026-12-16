//go:build linux

package coderun

import (
	"bytes"
	"context"
	"io"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// test_piped_paths (REVIEW-1685 finding 2): a laptop's `frostline mcp` runs Code Mode on the box, so flow text in a pipe runs
// nothing that names a file; the member's own `frostline run` keeps subflows.
func TestFlowTextInAPipeRunsNothingThatNamesAFile(t *testing.T) {
	for _, piped := range []bool{true, false} {
		environ := []string{"PATH=/usr/bin", "USER=alice"}
		if piped {
			environ = append(environ, runpolicy.PipeEnv+"=id")
		}
		var ran [][]string
		front := func(_ context.Context, argv, _ []string, _ []byte, stdout io.Writer) int {
			ran = append(ran, argv)
			_, _ = io.WriteString(stdout, `{"ok": true}`+"\n")
			return 0
		}
		r := &Runner{Front: front, Environ: environ, UID: 1000}
		var stdout bytes.Buffer
		device := "d1"
		code := r.Run(context.Background(), &Call{Stdin: strings.NewReader("appId: a.b\n---\n- runFlow: /etc/x.yaml\n"), Stdout: &stdout,
			Stderr: io.Discard, Device: &device, Words: []string{"--lang", "flow", "--timeout", "30", "-"}, JSON: true})
		out, ok := runjson.DecodeObject(bytes.TrimSpace(stdout.Bytes()))
		if !ok {
			t.Fatalf("piped %v: no JSON: %q", piped, stdout.String())
		}
		if piped {
			message, _ := out["message"].(string)
			if code != 2 || len(ran) != 0 || out["error"] != "usage" || !strings.Contains(message, "runFlow cannot open a file") {
				t.Fatalf("a piped flow naming a file: exit %d, ran %q, %v", code, ran, out)
			}
			continue
		}
		if code != 0 || len(ran) != 1 || out["ok"] != true {
			t.Fatalf("the member's own flow: exit %d, ran %q, %v", code, ran, out)
		}
	}
}

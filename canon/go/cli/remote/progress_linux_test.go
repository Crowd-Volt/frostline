package remote

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/schema"
)

const erased = "\r\x1b[K"

func writeRandom(t *testing.T, path string, size int) {
	t.Helper()
	data := make([]byte, size)
	_, _ = rand.Read(data)
	if err := os.WriteFile(path, data, 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
}

// stderrOf runs the call of one input and returns what it wrote on stderr.
func stderrOf(t *testing.T, r *rig, kind schema.IOKind, path string, tty bool, mode wire.OutputMode) (string, error) {
	t.Helper()
	return stderrFor(t.Context(), t, r, &schema.Grammar{Arguments: []*schema.Argument{{Name: "app", IOKind: kind}}}, path, tty, mode)
}

// stderrFor is what a remote call of grammar's one path argument, given path, writes on stderr.
func stderrFor(ctx context.Context, t *testing.T, r *rig, grammar *schema.Grammar, path string, tty bool, mode wire.OutputMode) (string, error) {
	t.Helper()
	raw, _ := json.Marshal(path)
	tr, err := callerio.PrepareRemote(ctx, grammar, schema.RawArgs{grammar.Arguments[0].Name: raw}, "")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(tr.Close)
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "app-test", Args: json.RawMessage(`{}`), Reply: wire.ReplyText,
		Output: mode, TTY: wire.TTY{Stderr: tty, Cols: 80}, Cwd: "/", Env: map[string]string{}, FDs: tr.Specs}
	var stderr bytes.Buffer
	_, err = r.caller.Call(ctx, call, tr, local.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil)
	return stderr.String(), err
}

func largeApp(t *testing.T) string {
	t.Helper()
	app := appTree(t)
	writeRandom(t, filepath.Join(app, "Binary"), 3<<20)
	return app
}

func TestATerminalShowsALargeUploadOnOneLineAndClearsIt(t *testing.T) {
	archive := filepath.Join(t.TempDir(), "My.ipa")
	writeRandom(t, archive, 3<<20)
	for _, tc := range []struct {
		name, path string
		kind       schema.IOKind
	}{{"My.app", largeApp(t), schema.InDir}, {"My.ipa", archive, schema.InFile}} {
		got, err := stderrOf(t, newRig(t, nil), tc.kind, tc.path, true, wire.OutputHuman)
		if err != nil {
			t.Fatal(err)
		}
		if !strings.HasPrefix(got, erased+"  Uploading "+tc.name+"  0 B of 3.") || !strings.Contains(got, " MB (0%)") ||
			!strings.HasSuffix(got, erased) || strings.Contains(got, "\n") {
			t.Errorf("%s: stderr %q", tc.name, got)
		}
	}
}

func TestAPipedOrJSONUploadWritesNothingOnStderr(t *testing.T) {
	app := largeApp(t)
	for _, tc := range []struct {
		mode wire.OutputMode
		tty  bool
	}{{wire.OutputHuman, false}, {wire.OutputJSON, true}, {wire.OutputJSON, false}} {
		if got, err := stderrOf(t, newRig(t, nil), schema.InDir, app, tc.tty, tc.mode); err != nil || got != "" {
			t.Errorf("tty %v, %s: stderr %q, %v", tc.tty, tc.mode, got, err)
		}
	}
}

// A box that already has the files is sent nothing, and nothing is said.
func TestASecondUploadHasNoLine(t *testing.T) {
	r, app := newRig(t, nil), largeApp(t)
	if _, err := stderrOf(t, r, schema.InDir, app, true, wire.OutputHuman); err != nil {
		t.Fatal(err)
	}
	if got, err := stderrOf(t, r, schema.InDir, app, true, wire.OutputHuman); err != nil || got != "" {
		t.Fatalf("stderr %q, %v", got, err)
	}
}

// The line is off the terminal before the failure is told.
func TestAFailedUploadClearsTheLine(t *testing.T) {
	r := newRig(t, func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			if req.Method == http.MethodPut && req.ContentLength > 1<<20 {
				w.WriteHeader(http.StatusTeapot)
				return
			}
			next.ServeHTTP(w, req)
		})
	})
	got, err := stderrOf(t, r, schema.InDir, largeApp(t), true, wire.OutputHuman)
	if err == nil || !strings.Contains(got, "Uploading My.app") || !strings.HasSuffix(got, erased) {
		t.Fatalf("stderr %q, %v", got, err)
	}
}

// An input packed or staged under a temporary name is shown by what the caller named.
func TestAPackedOrStagedUploadIsNamedAsTheCallerNamedIt(t *testing.T) {
	dir := t.TempDir()
	seed, flows := filepath.Join(dir, "Seed"), filepath.Join(dir, ".maestro")
	for _, folder := range []string{seed, flows} {
		if err := os.Mkdir(folder, 0o750); err != nil {
			t.Fatal(err)
		}
		writeRandom(t, filepath.Join(folder, "data"), 3<<20)
	}
	flow := filepath.Join(flows, "login.yaml")
	if err := os.WriteFile(flow, []byte("- back\n"), 0o644); err != nil { //nolint:gosec // a flow others may read
		t.Fatal(err)
	}
	push := &schema.Grammar{Prog: "frostline state push", Arguments: []*schema.Argument{{Name: "source", IOKind: schema.InFile}}}
	test := &schema.Grammar{Prog: "frostline test flow", Arguments: []*schema.Argument{{Name: "flow", IOKind: schema.FlowTree}}}
	piped := callerio.WithStdin(t.Context(), bytes.NewReader(make([]byte, 3<<20)))
	for _, tc := range []struct {
		grammar    *schema.Grammar
		name, path string
	}{{push, "Seed", seed}, {push, "stdin", "-"}, {test, "login.yaml", flow}} {
		got, err := stderrFor(piped, t, newRig(t, nil), tc.grammar, tc.path, true, wire.OutputHuman)
		if err != nil || !strings.HasPrefix(got, erased+"  Uploading "+tc.name+"  0 B of 3.") {
			t.Errorf("%s: stderr %q, %v", tc.name, got, err)
		}
	}
}

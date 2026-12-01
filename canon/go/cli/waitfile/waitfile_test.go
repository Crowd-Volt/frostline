package waitfile

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestOnlyAWaitForAFileIsTaken(t *testing.T) {
	t.Parallel()
	for _, tokens := range [][]string{{}, {"status"}, {"wait", "--for", "ready"}, {"wait"}, {"wait", "--for", "file"}, {"wait", "--for", "run-done", "x"},
		{"wait", "--for", "file", "a", "--timeout", "-1"}, {"wait", "--for", "file", "a", "--timeout=nan"}} {
		if _, ok := Run(t.Context(), tokens, true, &bytes.Buffer{}, &bytes.Buffer{}, nil, false); ok {
			t.Errorf("%v was taken", tokens)
		}
	}
	if arg, timeout, ok := parse([]string{"wait", "--for", "file:/tmp/x", "--timeout=12"}); !ok || arg != "/tmp/x" || timeout != 12 {
		t.Errorf("%q %v %v", arg, timeout, ok)
	}
}

func TestAFileThatAppearsAnswersWhatWasSeen(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "done.json")
	polls := 0
	sleep := func(context.Context, string) (func(context.Context, time.Duration) bool, func()) {
		return func(context.Context, time.Duration) bool {
			polls++
			if polls == 2 {
				_ = os.WriteFile(path, []byte("{}"), 0o600)
			}
			return true
		}, func() {}
	}
	var out bytes.Buffer
	code, ok := Run(t.Context(), []string{"wait", "--for", "file", path}, true, &out, &bytes.Buffer{}, sleep, false)
	var obj map[string]any
	if err := json.Unmarshal(out.Bytes(), &obj); !ok || code != 0 || err != nil || obj["ok"] != true || obj["for"] != "file" || obj["cmd"] != "wait" ||
		obj["arg"] != path || obj["seen"].(map[string]any)["bytes"] != 2.0 { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%d %v %v %s", code, ok, err, out.String())
	}
	out.Reset()
	if code, _ := Run(t.Context(), []string{"wait", "--for", "file", path}, false, &out, &bytes.Buffer{}, sleep, false); code != 0 ||
		!strings.HasPrefix(out.String(), "+ "+path+" is there (2 bytes) after ") {
		t.Fatalf("%d %q", code, out.String())
	}
}

func TestAFileThatNeverComesTimesOutWithWhatToRunNext(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "never")
	var out, errOut bytes.Buffer
	code, _ := Run(t.Context(), []string{"wait", "--for", "file", path, "--timeout", "0"}, true, &out, &errOut, nil, false)
	var obj map[string]any
	if err := json.Unmarshal(out.Bytes(), &obj); code != 5 || err != nil || obj["error"] != "timeout" || obj["timeout_s"] != 0.0 || obj["next"] != "ls -la "+path+"   (who writes it?)" ||
		obj["message"] != "file "+path+" did not happen within 0 s (wall time); last seen: exists=False" {
		t.Fatalf("%d %v %s", code, err, out.String())
	}
	out.Reset()
	if code, _ := Run(t.Context(), []string{"wait", "--for", "file", path, "--timeout", "0"}, false, &out, &errOut, nil, false); code != 5 || out.Len() != 0 ||
		!strings.HasPrefix(errOut.String(), "x file "+path+" did not happen") || !strings.Contains(errOut.String(), "\n  Next:  ls -la "+path) {
		t.Fatalf("%d %q %q", code, out.String(), errOut.String())
	}
}

func TestAFolderThePersonCannotReadStopsTheWaitAtOnce(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root reads every folder")
	}
	dir := filepath.Join(t.TempDir(), "closed")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(dir, 0o700) }) //nolint:gosec // a test folder
	var out bytes.Buffer
	code, _ := Run(t.Context(), []string{"wait", "--for", "file", filepath.Join(dir, "x")}, true, &out, &bytes.Buffer{}, nil, false)
	var obj map[string]any
	if err := json.Unmarshal(out.Bytes(), &obj); code != 1 || err != nil || obj["error"] != "stopped" || obj["why"] != "permission" ||
		!strings.Contains(obj["message"].(string), "(permission denied)") || obj["next"] != "pick a path you can read, or fix its folder: chmod a+rX "+dir { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%d %v %s", code, err, out.String())
	}
}

func TestTheServiceUserNeverLooksAtAFile(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "there")
	if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if _, taken := Run(t.Context(), []string{"wait", "--for", "file", path}, true, &out, &out, nil, true); taken || out.Len() != 0 {
		t.Fatalf("taken %t: %q", taken, out.String())
	}
}

// A file made in a folder that does not exist yet ends the wait the moment it is finished, not at the next look (the look is 2 s:
// a loaded box may take a while to run the writer's sleeps, but not the whole look).
func TestARealWaitIsWokenByTheFileItself(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "build", "out", "done.json")
	go func() {
		time.Sleep(120 * time.Millisecond)
		_ = os.MkdirAll(filepath.Dir(path), 0o700)
		time.Sleep(60 * time.Millisecond)
		_ = os.WriteFile(path, []byte("{}"), 0o600)
	}()
	var out bytes.Buffer
	began := time.Now()
	code, ok := Run(t.Context(), []string{"wait", "--for", "file", path, "--timeout", "10"}, true, &out, &bytes.Buffer{}, nil, false)
	took := time.Since(began)
	if !ok || code != 0 || took < 150*time.Millisecond || took > 1500*time.Millisecond {
		t.Fatalf("code %d ok %v after %v: %s", code, ok, took, out.String())
	}
}

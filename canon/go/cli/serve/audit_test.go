package serve

import (
	"bufio"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
)

func readAudit(t *testing.T, path string) []map[string]any {
	t.Helper()
	f, err := os.Open(path) //nolint:gosec // a test reads its own temp file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	var out []map[string]any
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		var m map[string]any
		if err := json.Unmarshal(sc.Bytes(), &m); err != nil {
			t.Fatalf("not a JSON line: %q: %v", sc.Text(), err)
		}
		out = append(out, m)
	}
	return out
}

func TestAuditWritesOneLinePerCallWithoutArguments(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Record(&https.Event{At: time.Unix(1_700_000_000, 5e6), Token: "laptop", Verb: "tap", Device: "alice-2", Route: "call", Outcome: "exit",
		Exit: 3, Elapsed: 1234 * time.Millisecond})
	a.Record(&https.Event{At: time.Unix(1_700_000_001, 0), Token: "laptop", Verb: "flow", Route: "call", Outcome: "refused:scope"})
	if err = a.Close(); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(filepath.Join(dir, auditFile))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("mode %v %v", info, err)
	}
	lines := readAudit(t, filepath.Join(dir, auditFile))
	if len(lines) != 2 || lines[0]["token"] != "laptop" || lines[0]["verb"] != "tap" || lines[0]["device"] != "alice-2" ||
		lines[0]["outcome"] != "exit" || lines[0]["exit"] != float64(3) || lines[0]["ms"] != float64(1234) ||
		lines[1]["outcome"] != "refused:scope" {
		t.Fatalf("lines %v", lines)
	}
	if len(lines[0]) != 8 { // at, token, route, verb, device, outcome, exit, ms: nothing else can leak in
		t.Fatalf("unexpected fields: %v", lines[0])
	}
}

// A blob request's line names the blob, the range and the bytes that moved, and only then: a call's line stays eight fields.
func TestAuditWritesBlobRequestFields(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	sha := strings.Repeat("ab", 32)
	a.Record(&https.Event{At: time.Unix(1_700_000_000, 0), Token: "agent", Route: "out", Outcome: "ok", Sha: sha, Range: "bytes=10-19", Bytes: 10})
	if err = a.Close(); err != nil {
		t.Fatal(err)
	}
	lines := readAudit(t, filepath.Join(dir, auditFile))
	if len(lines) != 1 || lines[0]["route"] != "out" || lines[0]["sha"] != sha || lines[0]["range"] != "bytes=10-19" ||
		lines[0]["bytes"] != float64(10) || lines[0]["outcome"] != "ok" {
		t.Fatalf("lines %v", lines)
	}
}

func TestAuditBoundsAndEscapesHostileNames(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Record(&https.Event{Token: "t", Verb: wireVerb("tap\n{\"forged\":1}\x00" + strings.Repeat("é", 100)), Route: "call", Outcome: "exit"})
	_ = a.Close()
	lines := readAudit(t, filepath.Join(dir, auditFile)) // one line, so the newline was escaped
	if len(lines) != 1 {
		t.Fatalf("a newline in a verb forged %d lines", len(lines))
	}
	if v, _ := lines[0]["verb"].(string); len(v) > auditField {
		t.Fatalf("verb is %d bytes", len(v))
	}
	if _, ok := lines[0]["forged"]; ok {
		t.Fatal("a verb injected a field")
	}
}

func TestAuditRefusesAnInsecureLog(t *testing.T) {
	dir := tokenDir(t)
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(other, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(dir, auditFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := OpenAudit(dir, nil); !errors.Is(err, ErrAudit) {
		t.Fatalf("a symlinked log: %v", err)
	}
	if err := os.Remove(filepath.Join(dir, auditFile)); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, auditFile), nil, 0o644); err != nil { //nolint:gosec // the test's wrong mode
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(dir, auditFile), 0o644); err != nil { //nolint:gosec // the test's wrong mode
		t.Fatal(err)
	}
	if _, err := OpenAudit(dir, nil); !errors.Is(err, ErrAudit) {
		t.Fatalf("a world-readable log: %v", err)
	}
	if err := os.Remove(filepath.Join(dir, auditFile)); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o755); err != nil { //nolint:gosec // the test's wrong mode
		t.Fatal(err)
	}
	if _, err := OpenAudit(dir, nil); !errors.Is(err, ErrAudit) {
		t.Fatalf("a shared directory: %v", err)
	}
}

func TestAuditRotatesAndStaysBounded(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Record(&https.Event{Token: "t", Verb: "tap", Route: "call", Outcome: "exit"})
	a.size = auditRotate - 10 // the next line crosses the limit
	a.Record(&https.Event{Token: "t", Verb: "look", Route: "call", Outcome: "exit"})
	a.Record(&https.Event{Token: "t", Verb: "key", Route: "call", Outcome: "exit"})
	_ = a.Close()
	old, cur := readAudit(t, filepath.Join(dir, auditOld)), readAudit(t, filepath.Join(dir, auditFile))
	if len(old) != 1 || old[0]["verb"] != "tap" || len(cur) != 2 || cur[0]["verb"] != "look" || cur[1]["verb"] != "key" {
		t.Fatalf("old %v current %v", old, cur)
	}
	if a.Dropped() != 0 {
		t.Fatalf("dropped %d", a.Dropped())
	}
}

// A rotation that fails (the old log's name is taken) loses the lines until it can try again, not until a restart.
func TestAuditSurvivesAFailedRotation(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	blocker := filepath.Join(dir, auditOld) // a non-empty directory: the rename onto it fails
	if err = os.MkdirAll(filepath.Join(blocker, "x"), 0o700); err != nil {
		t.Fatal(err)
	}
	a.Record(&https.Event{Token: "t", Verb: "tap", Route: "call", Outcome: "exit"})
	a.size = auditRotate - 10
	a.Record(&https.Event{Token: "t", Verb: "look", Route: "call", Outcome: "exit"}) // the rotation fails
	if a.Dropped() != 1 {
		t.Fatalf("dropped %d after a failed rotation", a.Dropped())
	}
	if err = os.RemoveAll(blocker); err != nil {
		t.Fatal(err)
	}
	a.Record(&https.Event{Token: "t", Verb: "key", Route: "call", Outcome: "exit"}) // the next line must reach the log
	_ = a.Close()
	if a.Dropped() != 1 {
		t.Fatalf("dropped %d: the log stayed dead after the failed rotation", a.Dropped())
	}
	got := readAudit(t, filepath.Join(dir, auditFile))
	if len(got) == 0 || got[len(got)-1]["verb"] != "key" {
		t.Fatalf("the line after the failed rotation is missing: %v", got)
	}
	a.Record(&https.Event{Token: "t", Verb: "tap", Route: "call", Outcome: "exit"}) // a closed log stays closed
	if a.Dropped() != 2 {
		t.Fatalf("a closed audit log reopened (dropped %d)", a.Dropped())
	}
}

func TestAuditWriteFailureNeverBlocksOrPanics(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	_ = a.f.Close() // the descriptor goes bad under the writer
	a.Record(&https.Event{Token: "t", Verb: "tap", Route: "call", Outcome: "exit"})
	if a.Dropped() != 1 {
		t.Fatalf("dropped %d", a.Dropped())
	}
	a.f = nil
	if err = a.Close(); err != nil {
		t.Fatal(err)
	}
}

func TestAuditConcurrentRecordsAreWholeLines(t *testing.T) {
	dir := tokenDir(t)
	a, err := OpenAudit(dir, nil)
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range 50 {
				a.Record(&https.Event{Token: "t", Verb: "tap", Route: "call", Outcome: "exit"})
			}
		}()
	}
	wg.Wait()
	_ = a.Close()
	if lines := readAudit(t, filepath.Join(dir, auditFile)); len(lines) != 1000 {
		t.Fatalf("%d lines", len(lines))
	}
}

func wireVerb(s string) wire.VerbName { return wire.VerbName(s) }

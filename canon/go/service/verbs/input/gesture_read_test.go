package inputverbs

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/schema"
	"frostline/service"
)

func newVerbs() *Verbs { return New(nil, nil, nil, nil) }

func gestureFile(t *testing.T, body string) *os.File {
	t.Helper()
	path := filepath.Join(t.TempDir(), "gesture.json")
	must(t, os.WriteFile(path, []byte(body), 0o600))
	file, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	t.Cleanup(func() { _ = file.Close() })
	return file
}

func TestAGestureIsReadAsABoundedCopy(t *testing.T) {
	t.Parallel()
	file := gestureFile(t, `[[[0,10,10],[300,20,20]]]`)
	got, err := newVerbs().readGesture(t.Context(), &service.Request{InputFile: file}, fileArgs())
	if err != nil || string(got) != `[[[0,10,10],[300,20,20]]]` {
		t.Fatalf("read %q, %v", got, err)
	}
	must(t, os.Truncate(file.Name(), maxGestureBytes+1))
	if _, err := newVerbs().readGesture(t.Context(), &service.Request{InputFile: file}, fileArgs()); err == nil || !strings.Contains(err.Error(), "size limit") {
		t.Fatalf("oversize gesture: %v", err)
	}
}

func TestAGestureThatIsNotOneIsRefusedBeforeItIsParsed(t *testing.T) {
	t.Parallel()
	if _, err := newVerbs().readGesture(t.Context(), &service.Request{}, fileArgs()); err == nil {
		t.Fatal("no file was accepted")
	}
	for _, body := range []string{`[[[0,10,10],[1e9,20,20]]]`, `not json`, `[]`, `[[[0,1,1]]]`} {
		if _, err := newVerbs().readGesture(t.Context(), &service.Request{InputFile: gestureFile(t, body)}, fileArgs()); err == nil {
			t.Errorf("%s was accepted", body)
		}
	}
}

func TestAWritableGestureFileIsRefusedAndACancelledReadAnswersNothing(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "gesture.json")
	writable, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = writable.Close() }()
	if _, readErr := newVerbs().readGesture(t.Context(), &service.Request{InputFile: writable}, fileArgs()); readErr == nil {
		t.Fatal("writable file admitted")
	}
	input, err := os.Open(path) //nolint:gosec // private test fixture
	must(t, err)
	defer func() { _ = input.Close() }()
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := newVerbs().readGesture(ctx, &service.Request{InputFile: input}, fileArgs()); err == nil {
		t.Fatal("a cancelled read answered")
	}
}

func fileArgs() *schema.GestureArgs { return &schema.GestureArgs{Values: []string{"paths.json"}} }

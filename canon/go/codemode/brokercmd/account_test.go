package brokercmd

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/codemode"
	"frostline/codemode/typecheck"
)

// counting is a compiler that holds every check until let go, counting those it runs at once.
type counting struct {
	let           chan struct{}
	running, most atomic.Int32
}

func (c *counting) Run(context.Context, string, []string) (output []byte, status int, err error) {
	now := c.running.Add(1)
	for most := c.most.Load(); now > most && !c.most.CompareAndSwap(most, now); most = c.most.Load() {
	}
	<-c.let
	c.running.Add(-1)
	return nil, 0, nil
}

func surfaceOfKit(t *testing.T) *typecheck.Surface {
	t.Helper()
	loaded, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	surface, err := typecheck.SurfaceOf(loaded)
	if err != nil {
		t.Fatal(err)
	}
	return surface
}

// A burst of scripts runs two checkers at once, and every script is still checked.
func TestAnAccountRunsTwoCheckersAtOnce(t *testing.T) {
	folder, surface := t.TempDir(), surfaceOfKit(t)
	t.Setenv("XDG_RUNTIME_DIR", folder)
	compiler := &counting{let: make(chan struct{})}
	const burst = 6
	reports := make(chan typecheck.Report, burst)
	for range burst {
		go func() {
			reports <- checkInPlace(t.Context(), &typecheck.Request{Script: "d.look()", Lang: "js"}, surface, compiler, folder)
		}()
	}
	for deadline := time.Now().Add(5 * time.Second); compiler.running.Load() < checkers && time.Now().Before(deadline); {
		time.Sleep(time.Millisecond)
	}
	time.Sleep(100 * time.Millisecond) // the other four have every chance to take a place they may not
	close(compiler.let)
	for range burst {
		if report := <-reports; report.Verdict != typecheck.Passed {
			t.Errorf("%s: %s", report.Verdict, report.Reason)
		}
	}
	if most := compiler.most.Load(); most != checkers {
		t.Errorf("%d checkers ran at once", most)
	}
}

// With both places held, a check waits its bound and is then unavailable; a script that opted out needs no place.
func TestAFullAccountLeavesTheScriptUnchecked(t *testing.T) {
	folder := t.TempDir()
	for range checkers {
		release, err := takePlace(t.Context(), folder, time.Second)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(release)
	}
	if _, err := takePlace(t.Context(), folder, 50*time.Millisecond); !errors.Is(err, errPlaces) {
		t.Fatalf("a third place: %v", err)
	}
	report := checkInPlace(t.Context(), &typecheck.Request{Script: "// @ts-nocheck\nd.look()", Lang: "js"}, surfaceOfKit(t), &counting{}, folder)
	if report.Verdict != typecheck.Skipped {
		t.Fatalf("%s: %s", report.Verdict, report.Reason)
	}
}

func TestACauseIsLoggedOnce(t *testing.T) {
	folder := t.TempDir()
	var said []string
	log := func(line string) error { said = append(said, line); return nil }
	noteUnchecked(folder, "the checker did not start (status 125): no Landlock", func(string) error { return errPlaces })
	noteUnchecked(folder, "the checker did not start (status 125): no Landlock", log) // the first could not be said
	noteUnchecked(folder, "the checker did not start (status 126): no Landlock", log) // only a number differs
	noteUnchecked(folder, "the checker ran past 2s", log)
	if len(said) != 2 || !strings.Contains(said[0], "no Landlock") || !strings.Contains(said[1], "ran past") {
		t.Fatalf("%q", said)
	}
	marks, err := filepath.Glob(filepath.Join(folder, "frostline-typecheck-said-*"))
	if err != nil || len(marks) != 2 {
		t.Fatalf("%v %v", marks, err)
	}
	old := time.Now().Add(-sayAgain - time.Minute)
	for _, mark := range marks {
		if err = os.Chtimes(mark, old, old); err != nil {
			t.Fatal(err)
		}
	}
	noteUnchecked(folder, "the checker ran past 2s", log)
	noteUnchecked(folder, "the checker ran past 2s", log)
	if len(said) != 3 {
		t.Fatalf("a day later it is said once more: %q", said)
	}
}

// Without a runtime folder the mark goes to the account's state folder.
func TestWithoutARuntimeFolderTheMarkIsInTheStateFolder(t *testing.T) {
	state := t.TempDir()
	t.Setenv("FROSTLINE_STATE", state)
	if got := markFolder(""); got != state {
		t.Errorf("%q", got)
	}
	if got := markFolder("/run/user/1"); got != "/run/user/1" {
		t.Errorf("%q", got)
	}
}

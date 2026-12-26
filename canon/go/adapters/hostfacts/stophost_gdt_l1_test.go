package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

// gdtL1Fg is a box whose foreground check fails, as a session store that errors does.
type gdtL1Fg struct {
	*stopBox
	err error
}

func (g gdtL1Fg) ForegroundLive(context.Context) (bool, error) { return false, g.err }

func (g gdtL1Fg) Starting(context.Context) (bool, error) { return false, g.err }

func gdtL1Begin(b *stopBox) (ports.StopBegin, error) {
	return b.stopper().Begin(context.Background(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
}

// L1-a: Python's unlink of pool-refill.json suppressed every OSError; Go fails the stop on any error but "no such file".
func TestBeginFailsWhenTheRefillRequestCannotBeRemoved(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	b.write(filepath.Join(b.d1(), "pool-epoch"), "3")
	// a request that is a folder with something in it: its removal fails with ENOTEMPTY
	req := filepath.Join(b.d1(), "pool-refill.json")
	if err := os.MkdirAll(filepath.Join(req, "x"), 0o750); err != nil {
		t.Fatal(err)
	}
	if _, err := gdtL1Begin(b); err == nil {
		t.Fatal("a refill request that could not be removed did not fail the stop")
	}
	if got := b.read(filepath.Join(b.d1(), "pool-epoch")); got != "3" {
		t.Fatalf("a failed stop bumped the epoch to %q", got)
	}
}

func TestBeginWithNoRefillRequestStillBumpsTheEpoch(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	got, err := gdtL1Begin(b)
	if err != nil || epochOf(got.PoolEpoch) != 1 {
		t.Fatalf("begin = %+v, %v", got, err)
	}
}

// L1-b: a pool.lock that cannot be opened (a folder) or is a link is a refusal whose next step names the lock's path (no retry clears
// it, so it is not busy, root round 3); Python raised the raw OSError.
func TestBeginRefusesWhenThePoolLockCannotBeOpenedOrIsALinkAndNamesThePath(t *testing.T) {
	for name, make := range map[string]func(t *testing.T, lock string){
		"a folder": func(t *testing.T, lock string) {
			if err := os.Mkdir(lock, 0o750); err != nil {
				t.Fatal(err)
			}
		},
		"a link": func(t *testing.T, lock string) {
			if err := os.Symlink(filepath.Join(filepath.Dir(lock), "elsewhere"), lock); err != nil {
				t.Fatal(err)
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			b := newStopBox(t)
			b.docs["d1"] = map[string]any{"id": "s1"}
			b.write(filepath.Join(b.d1(), "pool-epoch"), "3")
			make(t, filepath.Join(b.d1(), "pool.lock"))
			_, err := gdtL1Begin(b)
			var refused *ports.StopFailure
			lock := filepath.Join(b.d1(), "pool.lock")
			if !errors.As(err, &refused) || refused.Class != "error" || !strings.Contains(string(refused.Fields["next"]), lock) {
				t.Fatalf("err = %v (fields %s), want a refusal whose next names %s", err, refused.Fields, lock)
			}
			if b.read(filepath.Join(b.d1(), "pool-epoch")) != "3" {
				t.Fatal("a refused begin bumped the epoch")
			}
			if _, statErr := os.Lstat(filepath.Join(b.d1(), "elsewhere")); name == "a link" && statErr == nil {
				t.Fatal("the lock link was followed and created its target")
			}
		})
	}
}

// L1-c: a failing foreground check (the session store) leaves the paused build as it is and the stop goes on; Python failed
// the begin.
func TestBeginGoesOnWhenTheForegroundCheckFails(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	b.generating()
	now := 1_800_000_000.0
	b.frozen(map[string]any{"unit": "u", "since": now - 10, "hold_until": now - 1, "launching": false})
	before := b.read(filepath.Join(b.agent(), "bgcache.frozen"))
	s := b.stopper()
	s.Records = gdtL1Fg{b, errors.New("store down")}
	got, err := s.Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
	if err != nil || epochOf(got.PoolEpoch) != 1 {
		t.Fatalf("begin = %+v, %v; the stop must go on", got, err)
	}
	if len(b.thawed) != 0 || b.read(filepath.Join(b.agent(), "bgcache.frozen")) != before {
		t.Fatalf("a failed check released the build: thawed %v", b.thawed)
	}
}

// L1-d: an empty pause record {} is acted on (a record with no unit is removed, nothing thawed); Python ignored it and left it.
func TestAnEmptyPauseRecordIsActedOn(t *testing.T) {
	for _, phase := range []string{"begin", "end"} {
		t.Run(phase, func(t *testing.T) {
			b := newStopBox(t)
			b.docs["d1"] = map[string]any{"id": "s1"}
			b.write(filepath.Join(b.agent(), "bgcache.frozen"), "{}\n")
			s := b.stopper()
			if phase == "begin" {
				if _, err := s.Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{}); err != nil {
					t.Fatal(err)
				}
			} else if err := s.End(t.Context(), ports.RunAs{Device: "d1"}); err != nil {
				t.Fatal(err)
			}
			if got := b.read(filepath.Join(b.agent(), "bgcache.frozen")); got != "<none>" || len(b.thawed) != 0 {
				t.Fatalf("frozen %q, thawed %v; want the empty record removed and nothing thawed", got, b.thawed)
			}
		})
	}
}

// L1-e: null and wrong-typed fields read as 0; Python raised on them.
func TestNullAndWrongTypedFieldsOfThePauseAndBuildRecordsReadAsZero(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	now := 1_800_000_000.0
	b.write(filepath.Join(b.agent(), "bgcache.frozen"), `{"unit":"u","since":null,"t":"x","pid":null,"launching":true,"hold_until":"soon"}`)
	b.write(filepath.Join(b.agent(), "bgcache.json"), `{"frozen_s":"abc"}`)
	if _, err := gdtL1Begin(b); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"u"}) || b.read(filepath.Join(b.agent(), "bgcache.frozen")) != "<none>" {
		t.Fatalf("thawed %v, frozen %q", b.thawed, b.read(filepath.Join(b.agent(), "bgcache.frozen")))
	}
	if got := b.read(filepath.Join(b.agent(), "bgcache.json")); got != `{"frozen_s":"abc"}` {
		t.Fatalf("a pause with no start time changed the build record: %q", got)
	}
	// a wrong-typed frozen_s counts as 0 when the pause has a start
	b.frozen(map[string]any{"unit": "u2", "since": now - 10})
	if err := b.stopper().End(t.Context(), ports.RunAs{Device: "d1"}); err != nil {
		t.Fatal(err)
	}
	if got := b.read(filepath.Join(b.agent(), "bgcache.json")); got != "{\n \"frozen_s\": 10.0\n}\n" {
		t.Fatalf("build record %q, want frozen_s 10.0", got)
	}
}

// L1-e: trailing text after the first object is ignored (the first object is the record); Python took such a record as none.
func TestARecordWithTrailingTextReadsAsItsFirstObject(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1"}
	b.write(filepath.Join(b.agent(), "bgcache.frozen"), `{"unit":"u","since":1799999990.0} trailing`)
	b.write(filepath.Join(b.agent(), "bgcache.json"), `{"frozen_s": 2.5} trailing`)
	if _, err := gdtL1Begin(b); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"u"}) {
		t.Fatalf("thawed %v, want u", b.thawed)
	}
	if got := b.read(filepath.Join(b.agent(), "bgcache.json")); got != "{\n \"frozen_s\": 12.5\n}\n" {
		t.Fatalf("build record %q, want frozen_s 12.5", got)
	}
}

// L1-g: with no Thaw given, the unit is thawed by `systemctl --user thaw UNIT`, run in the core's own environment.
func TestTheUnitIsThawedBySystemctlInTheCoresEnvironment(t *testing.T) {
	bin, out := t.TempDir(), filepath.Join(t.TempDir(), "seen")
	script := "#!/bin/sh\nprintf '%s|%s' \"$*\" \"$XDG_RUNTIME_DIR\" > " + out + "\n"
	if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte(script), 0o700); err != nil { //nolint:gosec // a fake in the test's folder
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("XDG_RUNTIME_DIR", "/run/user/gdt")
	b := newStopBox(t)
	b.docs["bgcache"] = map[string]any{"id": "bg1"}
	b.frozen(map[string]any{"unit": "app-bg.service", "since": 1_799_999_990.0})
	s := b.stopper()
	s.Thaw = nil
	if _, err := s.Begin(t.Context(), ports.RunAs{Device: "bgcache", Solo: true}, ports.StopSpec{}); err != nil {
		t.Fatal(err)
	}
	if got := b.read(out); got != "--user thaw app-bg.service|/run/user/gdt" {
		t.Fatalf("systemctl ran as %q", got)
	}
}

// L1-h: the build's step is one at a time: a second device's stop never thaws while a thaw is in flight, and finds the pause
// gone and thaws nothing again. (That it waits the whole thaw, up to 15 s, is not pinned: a shorter hold would be fine.)
func TestASecondStopNeverThawsWhileAThawIsInFlightAndThawsNothingAgain(t *testing.T) {
	b := newStopBox(t)
	b.docs["bgcache"] = map[string]any{"id": "bg1"}
	b.docs["d1"] = map[string]any{"id": "s1"}
	b.frozen(map[string]any{"unit": "u", "since": 1_800_000_000.0 - 10})
	entered, release := make(chan struct{}, 2), make(chan struct{})
	calls := 0
	s := b.stopper()
	s.Thaw = func(context.Context, string) error {
		calls++
		entered <- struct{}{}
		<-release
		return nil
	}
	first, second := make(chan error, 1), make(chan error, 1)
	go func() {
		_, err := s.Begin(context.Background(), ports.RunAs{Device: "bgcache", Solo: true}, ports.StopSpec{})
		first <- err
	}()
	<-entered
	go func() {
		_, err := s.Begin(context.Background(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{})
		second <- err
	}()
	select {
	case <-entered:
		t.Fatal("a second stop thawed while the first thaw was still in flight")
	case <-time.After(300 * time.Millisecond):
	}
	close(release)
	if err := <-first; err != nil {
		t.Fatal(err)
	}
	if err := <-second; err != nil {
		t.Fatal(err)
	}
	if calls != 1 {
		t.Fatalf("thawed %d times, want once", calls)
	}
}

// L1-i: a stop meant for a launch the device's session took the place of (continues_sessions) is the one meant: the refill
// is withdrawn; a name not in the lineage leaves the pool alone.
func TestBeginMeansASessionNamedInTheLineageAndNoOtherName(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s2", "continues_sessions": []any{"s0", "s1"}}
	b.write(filepath.Join(b.d1(), "pool-refill.json"), `{}`)
	got, err := b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{Session: "s0"})
	if err != nil || epochOf(got.PoolEpoch) != 1 || b.read(filepath.Join(b.d1(), "pool-refill.json")) != "<none>" {
		t.Fatalf("begin for a lineage id = %+v, %v", got, err)
	}
	b.write(filepath.Join(b.d1(), "pool-refill.json"), `{}`)
	got, err = b.stopper().Begin(t.Context(), ports.RunAs{Device: "d1", Solo: true}, ports.StopSpec{Session: "other"})
	if err != nil || got.PoolEpoch != nil || b.read(filepath.Join(b.d1(), "pool-refill.json")) != "{}" {
		t.Fatalf("begin for a name outside the lineage = %+v, %v", got, err)
	}
}

// onboarding-3 (root 12-16): a build paused for a device's life (the up's `_admit` answered preempt pause, its record names
// the holder) stays paused through another device's down, its begin and its end, while that session lives; once the holder
// is gone the old rules apply, and a down of the build's own device still thaws it. MEASURED lab 5 (overlay of the Python
// side alone): the build was thawed within 40 s while the holder p2 still ran.
func TestAPausedBuildItsDeviceHoldsSurvivesOtherDowns(t *testing.T) {
	b := newStopBox(t)
	b.docs["d1"] = map[string]any{"id": "s1", "state": "ready"}
	b.docs["p2"] = map[string]any{"id": "agent-p2", "state": "ready"}
	now := 1_800_000_000.0
	b.frozen(map[string]any{"unit": "u", "since": now - 400, "hold_until": now - 1, "launching": false,
		"preempt": map[string]any{"agent-p2": "p2"}})
	if _, err := gdtL1Begin(b); err != nil {
		t.Fatal(err)
	}
	if err := b.stopper().End(context.Background(), ports.RunAs{Device: "d1"}); err != nil {
		t.Fatal(err)
	}
	if len(b.thawed) != 0 || b.read(filepath.Join(b.agent(), "bgcache.frozen")) == "<none>" {
		t.Fatalf("d1's down thawed a build p2 holds: thawed %v", b.thawed)
	}
	b.docs["p2"] = map[string]any{"id": "agent-p2", "state": "ended"}
	if _, err := gdtL1Begin(b); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"u"}) {
		t.Fatalf("with its holder gone the build was not resumed: thawed %v", b.thawed)
	}
	// onboarding-3 lab 5: p2's down refilled a free warm-pool standby under the same id: the host's, so it holds nothing.
	b.thawed = nil
	b.docs["p2"] = map[string]any{"id": "agent-p2", "state": "standby", "standby": map[string]any{"pool": true}}
	b.frozen(map[string]any{"unit": "u", "since": now - 400, "hold_until": now - 1, "preempt": map[string]any{"agent-p2": "p2"}})
	if err := b.stopper().End(context.Background(), ports.RunAs{Device: "d1"}); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"u"}) {
		t.Fatalf("a free standby held the build paused: thawed %v", b.thawed)
	}
	b.thawed = nil
	b.docs["p2"] = map[string]any{"id": "agent-p2", "state": "ready"}
	b.frozen(map[string]any{"unit": "u", "since": now - 10, "preempt": map[string]any{"agent-p2": "p2"}})
	if _, err := b.stopper().Begin(context.Background(), ports.RunAs{Device: "bgcache"}, ports.StopSpec{}); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(b.thawed, []string{"u"}) {
		t.Fatalf("a down of the build's own device left it frozen: thawed %v", b.thawed)
	}
}

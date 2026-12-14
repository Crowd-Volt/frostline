package hostfacts

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/ports"
)

// The request is the change, the interval for a route, then one "<lat> <lon>" line a point with six decimals.
func TestALocationRequestCarriesItsPointsAsTheHostReadsThem(t *testing.T) {
	t.Parallel()
	points := []ports.Coordinate{{Latitude: 37.3346, Longitude: -122.0090999}, {Latitude: -89.9999999, Longitude: 180}}
	if got := string(locationRequest("route", points, time.Second)); got != "route 1000\n37.334600 -122.009100\n-90.000000 180.000000\n" {
		t.Fatalf("route: %q", got)
	}
	if got := string(locationRequest("set", points[:1], 0)); got != "set\n37.334600 -122.009100\n" {
		t.Fatalf("set: %q", got)
	}
	if got := string(locationRequest("clear", nil, 0)); got != "clear\n" {
		t.Fatalf("clear: %q", got)
	}
	// the longest route the host takes, every point at its widest, fits one publish
	widest := make([]ports.Coordinate, ports.LocationRoutePointsMax)
	for i := range widest {
		widest[i] = ports.Coordinate{Latitude: -89.999999, Longitude: -179.999999}
	}
	if n := len(fmt.Appendf(nil, "%d\n", uint64(1)<<63)) + len(locationRequest("route", widest, 60*time.Second)); n > guest.MaxPublishBytes {
		t.Fatalf("a full route is %d bytes, over the publish cap %d", n, guest.MaxPublishBytes)
	}
}

// The display host writes the status line, and the guest can write any file in its frames folder: only the exact shape is an
// answer.
func TestLocationStatusReadsOnlyTheHostsExactLine(t *testing.T) {
	t.Parallel()
	good, seq, ok := parseLocationStatus("seq=1796907538817000000 outcome=done points=2401")
	if !ok || seq != 1796907538817000000 || good.Outcome != "done" || good.Points != 2401 {
		t.Fatalf("good line: %+v %d %v", good, seq, ok)
	}
	for _, line := range []string{
		"", "seq=7 outcome=done", "seq=7 outcome=Done points=1", "seq=x outcome=done points=1", "outcome=done seq=7 points=1",
		"seq=7 outcome=done points=1 extra=1", "seq=7 outcome=done points=-1", "seq=7 outcome=done points=01", "seq=07 outcome=done points=1",
		"seq=+7 outcome=done points=1", "seq=7\toutcome=done points=1", "seq=7  outcome=done points=1", "seq=7 outcome=done points=1\r",
		"seq=7 outcome=done points=99999", "seq=7 outcome=../done points=1", "seq=7 outcome=done points=1" + strings.Repeat(" ", locationLineMax),
	} {
		if got, _, ok := parseLocationStatus(line); ok {
			t.Errorf("%q read as %+v", line, got)
		}
	}
}

// fakeLocationHost answers each new request in frames as the display host's location follower does, until the test ends; each
// request it read goes on the channel it returns.
func fakeLocationHost(t *testing.T, frames, outcome string) <-chan string {
	t.Helper()
	done, stopped := make(chan struct{}), make(chan struct{})
	t.Cleanup(func() { close(done); <-stopped }) // joined: nothing of it runs after the test (a t.Error then panics under -race)
	got := make(chan string, 8)
	go func() {
		defer close(stopped)
		seen := ""
		for {
			select {
			case <-done:
				return
			case <-time.After(5 * time.Millisecond):
			}
			raw, err := os.ReadFile(filepath.Join(frames, locationRequestFile)) //nolint:gosec // a test folder
			if err != nil || string(raw) == seen {
				continue
			}
			seen = string(raw)
			select {
			case got <- seen:
			case <-done:
				return
			}
			seq, rest, _ := strings.Cut(seen, "\n")
			line := fmt.Sprintf("seq=%s outcome=%s points=%d\n", seq, outcome, strings.Count(rest, "\n")-1)
			stage := filepath.Join(frames, ".location")
			if os.WriteFile(stage, []byte(line), 0o600) == nil {
				_ = os.Rename(stage, filepath.Join(frames, locationStatusFile))
			}
		}
	}()
	return got
}

// Two requests in a row each get their own answer; an answer under another seq is not taken; no answer is a timed-out read.
func TestLocationRequestsFollowEachOtherAndTakeOnlyTheirOwnAnswer(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	sent := fakeLocationHost(t, frames, "done")
	route := []ports.Coordinate{{Latitude: 1, Longitude: 2}, {Latitude: 1.5, Longitude: 2.5}, {Latitude: 2, Longitude: 3}}
	for i, body := range [][]byte{locationRequest("route", route, time.Second), locationRequest("clear", nil, 0)} {
		state, err := askLocation(t.Context(), dir, body, 5*time.Second)
		if err != nil || state.Outcome != "done" || state.Points != []int{3, 0}[i] {
			t.Fatalf("request %d: %+v %v", i, state, err)
		}
	}
	if first, second := <-sent, <-sent; !strings.HasSuffix(first, "\nroute 1000\n1.000000 2.000000\n1.500000 2.500000\n2.000000 3.000000\n") ||
		!strings.HasSuffix(second, "\nclear\n") {
		t.Fatalf("requests %q then %q", first, second)
	}
	stale, staleFrames := sceneFrames(t)
	if err := os.WriteFile(filepath.Join(staleFrames, locationStatusFile), []byte("seq=7 outcome=done points=1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := askLocation(t.Context(), stale, locationRequest("clear", nil, 0), 100*time.Millisecond)
	var read *ports.ReadError
	if !errors.As(err, &read) || read.Kind != ports.ReadTimedOut || !errors.Is(err, errLocationAnswer) {
		t.Fatalf("a stale answer, no host: %v, want a timed-out read", err)
	}
}

// What the guest can put at location-status: none is an answer, none is followed out of
// frames, read past the line cap or waited on past the request's wait. An exact line in a plain file is believed: it is the
// device's own report.
func TestNoPlantAtLocationStatusIsAnAnswer(t *testing.T) {
	t.Parallel()
	outside := t.TempDir()
	answer := func(seq string) []byte { return []byte("seq=" + seq + " outcome=done points=2\n") }
	write := func(text func(seq string) string) func(path, seq string) error {
		return func(path, seq string) error { return os.WriteFile(path, []byte(text(seq)), 0o600) }
	}
	plants := map[string]func(path, seq string) error{
		"a link to a host file": func(path, seq string) error {
			target := filepath.Join(outside, "status-"+seq)
			if err := os.WriteFile(target, answer(seq), 0o600); err != nil {
				return fmt.Errorf("host file: %w", err)
			}
			return os.Symlink(target, path)
		},
		"a hard link": func(path, seq string) error {
			target := path + "-" + seq
			if err := os.WriteFile(target, answer(seq), 0o600); err != nil {
				return fmt.Errorf("link target: %w", err)
			}
			return os.Link(target, path)
		},
		"a fifo":   func(path, _ string) error { return syscall.Mkfifo(path, 0o600) },
		"a folder": func(path, _ string) error { return os.Mkdir(path, 0o700) },
		"a line past the cap": write(func(seq string) string {
			return "seq=" + seq + " outcome=done points=2" + strings.Repeat(" ", locationLineMax) + "\n"
		}),
		"a sparse GiB": func(path, seq string) error {
			f, err := os.Create(path) //nolint:gosec // a test folder
			if err != nil {
				return fmt.Errorf("sparse file: %w", err)
			}
			if _, err = f.Write(answer(seq)); err == nil {
				err = f.Truncate(1 << 30)
			}
			return errors.Join(err, f.Close())
		},
		"tabs and a carriage return": write(func(seq string) string { return "seq=" + seq + "\toutcome=done\vpoints=2\r\n" }),
		"a leading zero":             write(func(seq string) string { return "seq=0" + seq + " outcome=done points=2\n" }),
		"a plus sign":                write(func(seq string) string { return "seq=+" + seq + " outcome=done points=2\n" }),
		"points past a u16":          write(func(seq string) string { return "seq=" + seq + " outcome=done points=65538\n" }),
		"two lines": write(func(seq string) string {
			return "seq=" + seq + " outcome=done points=2\nseq=" + seq + " outcome=done points=2\n"
		}),
		"a NUL for the newline": write(func(seq string) string { return "seq=" + seq + " outcome=done points=2\x00" }),
	}
	route := locationRequest("route", []ports.Coordinate{{}, {Latitude: 1}}, time.Second)
	const wait = 300 * time.Millisecond
	for name, plant := range plants {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			dir, frames := sceneFrames(t)
			plantOnEachRequest(t, frames, locationRequestFile, func(seq string) {
				renameInto(t, frames, locationStatusFile, func(path string) error { return plant(path, seq) })
			})
			start := time.Now()
			state, err := askLocation(t.Context(), dir, route, wait)
			if took := time.Since(start); err == nil || !errors.Is(err, errLocationAnswer) || took > wait+2*time.Second {
				t.Fatalf("read as %+v, %v after %s", state, err, took)
			}
		})
	}
	t.Run("the exact line", func(t *testing.T) {
		t.Parallel()
		dir, frames := sceneFrames(t)
		plantOnEachRequest(t, frames, locationRequestFile, func(seq string) {
			renameInto(t, frames, locationStatusFile, func(path string) error { return os.WriteFile(path, answer(seq), 0o600) })
		})
		if state, err := askLocation(t.Context(), dir, route, 5*time.Second); err != nil || state.Outcome != "done" || state.Points != 2 {
			t.Fatalf("%+v %v", state, err)
		}
	})
}

// What the guest can put at location-request before the core writes one: the core never writes through it, never
// creates a file outside frames and never waits on it; a folder in the way is an error at once.
func TestNoPlantAtLocationRequestIsWrittenThrough(t *testing.T) {
	t.Parallel()
	const wait = 200 * time.Millisecond
	for _, name := range []string{"link", "dangling link", "fifo", "hard link"} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			outside := t.TempDir()
			victim, absent := filepath.Join(outside, "victim"), filepath.Join(outside, "absent")
			if err := os.WriteFile(victim, []byte("keep"), 0o600); err != nil {
				t.Fatal(err)
			}
			dir, frames := sceneFrames(t)
			request, other := filepath.Join(frames, locationRequestFile), filepath.Join(frames, "other")
			var err error
			switch name {
			case "link":
				err = os.Symlink(victim, request)
			case "dangling link":
				err = os.Symlink(absent, request)
			case "fifo":
				err = syscall.Mkfifo(request, 0o600)
			default:
				if err = os.WriteFile(other, []byte("keep"), 0o600); err == nil {
					err = os.Link(other, request)
				}
			}
			if err != nil {
				t.Fatal(err)
			}
			start := time.Now()
			if _, err = askLocation(t.Context(), dir, locationRequest("clear", nil, 0), wait); !errors.Is(err, errLocationAnswer) {
				t.Fatalf("no host, so no answer: %v", err)
			}
			if took := time.Since(start); took > wait+2*time.Second {
				t.Fatalf("took %s", took)
			}
			kept, _ := os.ReadFile(victim) //nolint:gosec // a test folder
			info, statErr := os.Lstat(request)
			if _, absentErr := os.Stat(absent); string(kept) != "keep" || absentErr == nil || statErr != nil || !info.Mode().IsRegular() {
				t.Fatalf("victim %q, outside created %v, request %v %v", kept, absentErr == nil, info, statErr)
			}
			if name == "hard link" {
				if kept, _ := os.ReadFile(other); string(kept) != "keep" { //nolint:gosec // a test folder
					t.Fatalf("the other name of the hard link now holds %q", kept)
				}
			}
		})
	}
	t.Run("folder", func(t *testing.T) {
		t.Parallel()
		dir, frames := sceneFrames(t)
		if err := os.Mkdir(filepath.Join(frames, locationRequestFile), 0o700); err != nil {
			t.Fatal(err)
		}
		start := time.Now()
		if _, err := askLocation(t.Context(), dir, locationRequest("clear", nil, 0), wait); err == nil || time.Since(start) > wait+2*time.Second {
			t.Fatalf("a folder in the way is an error at once: %v after %s", err, time.Since(start))
		}
	})
}

package agentdevice

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"
)

// filmer is the front of a launch that records: record writes a film into the folder it is given.
type filmer struct {
	film   string
	refuse string
	folder string
	calls  []string
}

func (f *filmer) run(_ context.Context, _ time.Duration, args ...string) (int, []byte) {
	f.calls = append(f.calls, strings.Join(args, " "))
	if len(args) < 3 {
		return 2, nil
	}
	if f.refuse != "" {
		return 1, []byte(`{"ok":false,"error":"disk","message":"` + f.refuse + `","next":"frostline app list"}`)
	}
	if args[1] != "--stop" {
		f.folder = filepath.Dir(args[1])
		return 0, []byte(`{"ok":true}`)
	}
	if os.Mkdir(args[2], 0o700) != nil || f.film != "" && os.WriteFile(filepath.Join(args[2], "video.mp4"), []byte(f.film), 0o600) != nil {
		return 1, nil
	}
	return 0, []byte(`{"ok":true,"seconds":7.5}`)
}

func (f *filmer) left() bool {
	_, err := os.Stat(f.folder)
	return !errors.Is(err, os.ErrNotExist)
}

var randomPart = regexp.MustCompile(`\S*frostline-agent-device-\d+`)

func (f *filmer) asked() []string {
	out := make([]string, 0, len(f.calls))
	for _, call := range f.calls {
		out = append(out, randomPart.ReplaceAllString(call, "OWN"))
	}
	return out
}

func TestARecordingIsHandedOver(t *testing.T) {
	front := &filmer{film: "a film"}
	a, run := logRig(&logCore{})
	a.front, a.owner = front.run, "12:34"
	if _, refused := run(t, "record", "stop"); refused == nil {
		t.Error("a recording that does not run was ended")
	}
	started, refused := run(t, "record", "start", "/home/someone/film.mp4")
	if refused != nil || started["recording"] != "started" || started["showTouches"] != true || started["outPath"] != filmName {
		t.Fatalf("start: %v %v", started, refused)
	}
	if _, refused = run(t, "record", "start"); refused == nil || refused.Reason != "recording_active" {
		t.Errorf("a second recording: %v", refused)
	}
	front.refuse = "busy"
	if _, refused = run(t, "record", "stop"); refused == nil || refused.Message != "busy" || !front.left() {
		t.Errorf("a stop that failed: %v, folder left: %v", refused, front.left())
	}
	front.refuse = ""
	stopped, refused := run(t, "record", "stop")
	if refused != nil || stopped["recording"] != "stopped" || stopped["durationMs"] != 7500.0 {
		t.Fatalf("stop: %v %v", stopped, refused)
	}
	artifacts, _ := stopped["artifacts"].([]any)
	if len(artifacts) != 1 || at(artifacts[0], "field") != "outPath" {
		t.Fatalf("artifacts: %v", artifacts)
	}
	if film, ok := a.artifacts.take(text(at(artifacts[0], "artifactId"))); !ok || string(film) != "a film" {
		t.Errorf("the film is %q", film)
	}
	if front.left() {
		t.Error("the folder of the recording is still there")
	}
	// No word of the request is in a command, and the recorder ends with this process.
	want := []string{"record OWN/take --background --video --seconds 120 --fps 15 --touches --owner 12:34", "record --stop OWN/take", "record --stop OWN/take"}
	if got := front.asked(); !slices.Equal(got, want) {
		t.Errorf("asked for %q", got)
	}
}

func TestARecordingThatCannotBe(t *testing.T) {
	a, run := logRig(&logCore{})
	if _, refused := run(t, "record", "start"); refused == nil || refused.Code != codeUnsupported {
		t.Errorf("without a front: %v", refused)
	}
	front := &filmer{refuse: "no room"}
	a.front = front.run
	if _, refused := run(t, "record", "start"); refused == nil || refused.Message != "no room" || refused.Hint != "frostline app list" || a.take != nil {
		t.Errorf("a start that failed: %+v", refused)
	}
	for _, words := range [][]string{{}, {"pause"}, {"start", "a", "b"}} {
		if _, refused := run(t, "record", words...); refused == nil || refused.Code != codeInvalidArgs {
			t.Errorf("record %v: %v", words, refused)
		}
	}
	front.refuse, front.film = "", strings.Repeat("x", maxArtifact+1)
	for _, want := range []string{"the film is larger than 8 MiB", "the recording has no film: this machine has no ffmpeg that could make one"} {
		if _, refused := run(t, "record", "start"); refused != nil {
			t.Fatal(refused)
		}
		if _, refused := run(t, "record", "stop"); refused == nil || refused.Message != want || front.left() || a.take != nil {
			t.Errorf("got %v, want %s", refused, want)
		}
		front.film = ""
	}
}

func TestTheLaunchEndsItsRecording(t *testing.T) {
	front := &filmer{film: "a film"}
	a, run := logRig(&logCore{})
	a.front = front.run
	if _, refused := run(t, "record", "start"); refused != nil {
		t.Fatal(refused)
	}
	a.endTake(t.Context())
	if calls := front.asked(); len(calls) != 2 || calls[1] != "record --stop OWN/take" || front.left() {
		t.Errorf("at the end: %q, folder left: %v", calls, front.left())
	}
	a.endTake(t.Context())
	if len(front.calls) != 2 {
		t.Error("nothing ran, and it was ended")
	}
	if owner := selfOwner(); !regexp.MustCompile(`^[0-9]+:[0-9]+$`).MatchString(owner) {
		t.Errorf("this process is %q to a recorder", owner)
	}
}

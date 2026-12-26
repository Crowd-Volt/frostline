package autopsy

import (
	"bytes"
	"strings"
	"testing"
	"time"
)

// runFiles is a run folder in memory: the files of its top and of its folder run/.
type runFiles map[string]string

func (runFiles) Label() string    { return "" }
func (runFiles) Identity() string { return "mem" }
func (r runFiles) Dir(rel string) (entries []Entry, ok bool) {
	for name := range r {
		if folder, base, nested := strings.Cut(name, "/"); nested && folder == rel {
			entries = append(entries, Entry{Name: base, Regular: true})
		} else if !nested && rel == "" {
			entries = append(entries, Entry{Name: name, Regular: true})
		}
	}
	return entries, len(entries) > 0
}

func (r runFiles) Open(rel string) (File, Refusal) {
	text, ok := r[rel]
	if !ok {
		return nil, Refusal{}
	}
	return memFile{bytes.NewReader([]byte(text))}, Refusal{}
}

// A device that came up and was ended by `down` did not stall at its start: its timeline ends with a reason and, for a native app, has
// no line of the first picture. One that never came up still did.
func TestADeviceThatCameUpDidNotStallAtItsStart(t *testing.T) {
	t.Parallel()
	waited := `{"argv":["wait","Nothere"],"result":{"ok":false,"error":"timeout","message":"no visible node labelled 'Nothere' after 2.0 s"}}` + "\n"
	ended := `{"event":"end","reason":"terminated"}` + "\n"
	for name, c := range map[string]struct {
		session  *Obj
		timeline string
		stalled  bool
	}{
		"ended by down":              {NewObj("state", "ended", "ui", true, "reason", "down"), ended, false},
		"a React Native app's":       {NewObj("state", "ended", "reason", "down"), `{"event":"first-ui-frame","since_eval":0.4}` + "\n" + ended, false},
		"it never drew":              {NewObj("state", "failed", "ui", false, "reason", "no first UI"), ended, true},
		"nobody says whether it did": {NewObj("state", "ended"), `{"event":"end","reason":"timeout"}` + "\n", true},
	} {
		files := runFiles{"run/timeline.jsonl": c.timeline, "agent-calls.jsonl": waited}
		out := Analyze(&Source{Run: files, Session: c.session, Name: "r"}, Options{Now: func() time.Time { return time.Unix(0, 0) }, Seconds: 60})
		v := out.Obj("verdict")
		if stalled := v.Str("signature") == "startup-stall"; stalled != c.stalled {
			t.Errorf("%s: %s", name, marshal(v))
		}
	}
}

// The next calls of an autopsy read the run it is about: the phone may have had another run since, and "last" would be that one.
func TestTheNextCallsReadTheRunOfTheAutopsy(t *testing.T) {
	t.Parallel()
	const run = "20261225T010203-0a1b2c"
	files := runFiles{
		"run/launch.stdout": `{"installed":true,"controller":"/runs/app-h85-I-20261223T100000Z-0a1b2c"}` + "\n",
		"app.stderr":        strings.Repeat("linux-display daemon-spawn tag=backboardd pid=9\n", 4),
	}
	out := Analyze(&Source{Run: files, Session: NewObj("state", "failed"), Name: run, Phone: "d1", ControllerParent: "/runs",
		OpenCtl: func(string) (Folder, ControllerStep) { return files, ControllerFound }}, Options{Now: func() time.Time { return time.Unix(0, 0) }, Seconds: 60})
	named := 0
	for _, a := range out.Obj("hints").List("next_actions") {
		command := asObj(a).Str("command")
		if strings.Contains(command, "--run last") {
			t.Errorf("%q reads whatever ran last", command)
		}
		if strings.Contains(command, "--run "+run) {
			named++
		}
	}
	if named == 0 {
		t.Errorf("no next call reads run %s: %s", run, marshal(out.Obj("hints")))
	}
}

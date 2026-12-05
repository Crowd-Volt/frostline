package webgl

import (
	"bytes"
	"context"
	"os"
	"strings"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

type logFile struct {
	*bytes.Reader
	inode uint64
}

func (logFile) Close() error                 { return nil }
func (f logFile) Identity() (uint64, uint64) { return 1, f.inode }

type logs struct {
	doc   string
	text  string
	inode uint64
	opens int
}

func (l *logs) Session(_ context.Context, device string) ([]byte, error) {
	if device != "solo" && device != "a1" {
		return nil, os.ErrNotExist
	}
	return []byte(l.doc), nil
}

func (l *logs) Open(_ context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	l.opens++
	if dir != model.NewGuestPath("/s/launch/r/1") || name != "stderr.log" {
		return nil, os.ErrNotExist
	}
	return logFile{bytes.NewReader([]byte(l.text)), l.inode}, nil
}

type apps struct {
	err   error
	filed []string
	off   bool
}

func (a *apps) AskedForWebGL(_ context.Context, bundleID string) (bool, error) {
	if a.err == nil {
		a.filed = append(a.filed, bundleID)
	}
	return !a.off, a.err
}

func watch(l *logs) *Watch { return &Watch{Logs: l, Apps: &apps{}} }

const plain = `{"id":"s1","app_run":"/s/launch/r/1","variant":"lean","app":{"bundle_id":"com.example.a"}}`

const marked = "frostline-wkbridge pid=9 " + Mark + ": a page asked for WebGL and this launch has it off\n"

func check(t *testing.T, w *Watch, id string, first bool) {
	t.Helper()
	if got := w.Check(t.Context(), "", id); got != first {
		t.Fatalf("first=%v, want %v", got, first)
	}
}

func TestTheRequestIsToldOnce(t *testing.T) {
	l := &logs{doc: plain, text: "app line\n"}
	box := &apps{}
	w := &Watch{Logs: l, Apps: box}
	check(t, w, "", false)
	l.text += marked
	check(t, w, "", true)
	opens := l.opens
	check(t, w, "s1", false)
	if len(box.filed) != 1 || box.filed[0] != "com.example.a" {
		t.Fatalf("filed %v", box.filed)
	}
	if l.opens != opens {
		t.Fatalf("a session known to have asked was read again")
	}
}

func TestTheLogIsReadOnFromWhereItStopped(t *testing.T) {
	half := len(marked) - len(": a page asked for WebGL and this launch has it off\n") - 5
	for name, head := range map[string]int{"short": 3, "long": 3*chunk + 7, "beyond one call": perCall + 5*chunk} {
		t.Run(name, func(t *testing.T) {
			before := strings.Repeat("x", head)
			l := &logs{doc: plain, text: before + marked[:half]} // the mark's line is half written
			w := watch(l)
			for range 4 {
				check(t, w, "", false)
			}
			if got := w.sessions["s1"].offset; got < int64(head)-int64(len(Mark)) {
				t.Fatalf("offset %d after reading %d bytes", got, head+half)
			}
			l.text = before + marked
			check(t, w, "", true)
		})
	}
}

func TestAMarkAcrossTwoChunksIsFound(t *testing.T) {
	for _, at := range []int{chunk - len(Mark) + 1, chunk - 1, chunk, 2*chunk - len(Mark) - 3, perCall - 4} {
		w := watch(&logs{doc: plain, text: strings.Repeat("y", at) + Mark + "\n"})
		found := false
		for range 2 {
			found = found || w.Check(t.Context(), "", "")
		}
		if !found {
			t.Fatalf("a mark at %d was not found", at)
		}
	}
}

func TestAnotherLogStartsOver(t *testing.T) {
	l := &logs{doc: plain, text: strings.Repeat("z", 4096)}
	w := watch(l)
	check(t, w, "", false)
	l.text, l.inode = Mark+"\n"+strings.Repeat("z", 8192), 2 // the same name, another file: a relaunch
	check(t, w, "", true)
}

func TestSessionsWithNothingToLearnAreNotRead(t *testing.T) {
	for name, doc := range map[string]string{
		"webgl on":      strings.Replace(plain, "lean", "lean+webgl", 1),
		"told off":      strings.Replace(plain, "lean", "nowebgl", 1),
		"a UI test":     strings.Replace(plain, `"variant"`, `"xct":{"mode":"ui"},"variant"`, 1),
		"no app":        `{"id":"s1","app_run":"/s/launch/r/1"}`,
		"no app run":    `{"id":"s1","app":{"bundle_id":"com.example.a"}}`,
		"not a session": `[]`,
	} {
		l := &logs{doc: doc, text: marked}
		check(t, watch(l), "", false)
		if l.opens != 0 {
			t.Fatalf("%s: the log was read", name)
		}
	}
	l := &logs{doc: plain, text: marked}
	check(t, watch(l), "another", false)
	if watch(l).Check(t.Context(), "a2", "") {
		t.Fatal("a device with no session asked")
	}
	check(t, nil, "", false)
}

func TestAnAppThatCouldNotBeFiledIsTriedAgain(t *testing.T) {
	l := &logs{doc: plain, text: marked}
	box := &apps{err: os.ErrPermission}
	w := &Watch{Logs: l, Apps: box}
	if got := w.Note(t.Context(), ""); got != "" {
		t.Fatalf("an agent was told of an app that is not filed: %q", got)
	}
	box.err = nil
	if got := w.Note(t.Context(), ""); got != LookNote {
		t.Fatalf("the next look got %q", got)
	}
}

func TestAnAppSetOffIsNotToldOfNorFiledAgain(t *testing.T) {
	box := &apps{off: true}
	w := &Watch{Logs: &logs{doc: plain, text: marked}, Apps: box}
	for range 2 {
		if got := w.Note(t.Context(), ""); got != "" {
			t.Fatalf("an agent was told of an app set off: %q", got)
		}
	}
	if len(box.filed) != 1 {
		t.Fatalf("asked of the box %v", box.filed)
	}
}

func TestOneLookGetsTheNote(t *testing.T) {
	w := watch(&logs{doc: plain, text: marked})
	if got := w.Note(t.Context(), ""); got != LookNote {
		t.Fatalf("the first look got %q", got)
	}
	if got := w.Note(t.Context(), ""); got != "" {
		t.Fatalf("the second look got %q", got)
	}
}

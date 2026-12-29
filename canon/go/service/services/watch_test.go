package services

import (
	"bytes"
	"context"
	"fmt"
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
	doc, text string
	inode     uint64
}

func (l *logs) Session(_ context.Context, device string) ([]byte, error) {
	if device != "solo" {
		return nil, os.ErrNotExist
	}
	return []byte(l.doc), nil
}

func (l *logs) Open(_ context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	if dir != model.NewGuestPath("/s/launch/r/1") || name != "stderr.log" {
		return nil, os.ErrNotExist
	}
	return logFile{bytes.NewReader([]byte(l.text)), l.inode}, nil
}

const (
	plain   = `{"id":"s1","app_run":"/s/launch/r/1"}`
	refused = `linux-display service-refused name=com.apple.apsd sender=9 asker=app label=com.apple.apsd reached="push notifications" why="it keeps a line open" mono_us=4956285511` + "\n"
	unknown = `linux-display service-unknown name=com.apple.nobody sender=9 asker=app label=- reached="-" why="-"` + "\n"
)

func told(t *testing.T, w *Watch, want ...string) {
	t.Helper()
	got := make([]string, 0, len(want))
	for _, m := range w.Learned(t.Context(), "") {
		got = append(got, m.Line())
	}
	if strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Fatalf("told %q, want %q", got, want)
	}
}

func TestEachServiceIsToldOnce(t *testing.T) {
	l := &logs{doc: plain, text: "app line\n"}
	w := &Watch{Logs: l}
	told(t, w)
	l.text += refused + refused[:40]
	told(t, w, "the app asked iOS for com.apple.apsd (push notifications) and did not get it: it keeps a line open")
	l.text = l.text[:len(l.text)-40] + unknown + refused
	told(t, w, "the app asked iOS for com.apple.nobody and did not get it: this iOS has no service of that name")
	told(t, w)
	l.text, l.inode = refused, 2 // a relaunch: the session has told it
	told(t, w)
	l.doc = strings.Replace(plain, "s1", "s2", 1)
	told(t, w, "the app asked iOS for com.apple.apsd (push notifications) and did not get it: it keeps a line open")
}

func TestALongLogIsReadToItsEnd(t *testing.T) {
	for _, head := range []int{chunk - len(refused) + 3, chunk, 3*chunk + 7, perCall + 5*chunk} {
		w := &Watch{Logs: &logs{doc: plain, text: strings.Repeat("x", head) + "\n" + refused}}
		found := 0
		for range 3 {
			found += len(w.Learned(t.Context(), ""))
		}
		if found != 1 {
			t.Fatalf("a line behind %d bytes was told %d times", head, found)
		}
	}
}

func TestManyAreToldInTurn(t *testing.T) {
	text := ""
	for i := range perLook + 3 {
		text += fmt.Sprintf("linux-display service-unknown name=com.apple.n%d sender=9 asker=app label=- reached=\"-\" why=\"-\"\n", i)
	}
	w := &Watch{Logs: &logs{doc: plain, text: text}}
	for _, want := range []int{perLook, 3, 0} {
		if got := len(w.Learned(t.Context(), "")); got != want {
			t.Fatalf("told %d, want %d", got, want)
		}
	}
}

func TestALineOfTheAppsOwnIsCut(t *testing.T) {
	for text, want := range map[string]string{
		"x" + refused: "",
		strings.Replace(refused, "asker=app", "asker=service", 1):                                         "",
		strings.Replace(refused, "name=com.apple.apsd", "name=dev.example", 1):                            "",
		strings.Replace(refused, "it keeps a line open", "\x1b[31mred\u202e"+strings.Repeat("w", 900), 1): "[31mred" + strings.Repeat("w", words-7) + "...",
	} {
		got := (&Watch{Logs: &logs{doc: plain, text: text}}).Learned(t.Context(), "")
		why := ""
		for _, m := range got {
			why += m.Why
		}
		if why != want || (want == "" && len(got) != 0) {
			t.Fatalf("%q told %q", text[:40], got)
		}
	}
	if (*Watch)(nil).Learned(t.Context(), "") != nil || (&Watch{Logs: &logs{doc: "{}"}}).Learned(t.Context(), "") != nil || (&Watch{Logs: &logs{}}).Learned(t.Context(), "a2") != nil {
		t.Fatal("told of a phone that has no record")
	}
}

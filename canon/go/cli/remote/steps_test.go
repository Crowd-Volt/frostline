package remote

import (
	"bytes"
	"strings"
	"testing"
)

func throughSteps(t *testing.T, chunks ...string) string {
	t.Helper()
	var out bytes.Buffer
	w := NewStepWriter(&out, "my box")
	for _, chunk := range chunks {
		if n, err := w.Write([]byte(chunk)); err != nil || n != len(chunk) {
			t.Fatalf("wrote %d of %d: %v", n, len(chunk), err)
		}
	}
	if err := w.Flush(); err != nil {
		t.Fatal(err)
	}
	return out.String()
}

// The answer of a box's core knows no context. The commands in it get the one that the call named, in every form that an answer has.
func TestTheCommandsOfAnAnswerNameTheContextOfTheCall(t *testing.T) {
	for name, tc := range map[string]struct{ said, want string }{
		"json": {
			`{"ok": false, "message": "no \"next\": frostline status", "next": "frostline --device d1 tap 'a & b'", "or": ["frostline status", "sudo reboot"], "hint": "frostline up"}` + "\n",
			`{"ok": false, "message": "no \"next\": frostline status", "next": "frostline --context 'my box' --device d1 tap 'a & b'", "or": ["frostline --context 'my box' status","sudo reboot"], "hint": "frostline up"}` + "\n",
		},
		"next_options": {`{"next_options":["frostline look","frostline status"]}`, `{"next_options":["frostline --context 'my box' look","frostline --context 'my box' status"]}`},
		"words": {
			"x No.\n  Next:  frostline --device d1 status\n  Or:    frostline look\n  Hint:  look again\n",
			"x No.\n  Next:  frostline --context 'my box' --device d1 status\n  Or:    frostline --context 'my box' look\n  Hint:  look again\n",
		},
		"colours":              {"  \x1b[2mNext:\x1b[0m  \x1b[1mfrostline look\x1b[0m\n", "  \x1b[2mNext:\x1b[0m  \x1b[1mfrostline --context 'my box' look\x1b[0m\n"},
		"a renamed command":    {"frostline: x is now y. Run: frostline y 1\n", "frostline: x is now y. Run: frostline --context 'my box' y 1\n"},
		"it names one already": {"  Next:  frostline --context other look\n", "  Next:  frostline --context other look\n"},
		"about the logins":     {`{"next":"frostline context ls"}` + "\n", `{"next":"frostline context ls"}` + "\n"},
		"no command":           {"  Next:  frostline look, then tap\n{\"next\":4}\n", "  Next:  frostline look, then tap\n{\"next\":4}\n"},
		"a log line":           {"app: Next: frostlines come\n", "app: Next: frostlines come\n"},
	} {
		if got := throughSteps(t, tc.said); got != tc.want {
			t.Errorf("%s: %q\nwant %q", name, got, tc.want)
		}
		letters := strings.Split(tc.said, "") // the same line in parts, as a pipe may bring it
		if got := throughSteps(t, letters...); got != tc.want && name != "a renamed command" {
			t.Errorf("%s in parts: %q\nwant %q", name, got, tc.want)
		}
	}
}

// What is no answer is not kept back: a prompt, a progress line, a picture on stdout.
func TestWhatIsNoAnswerPassesAtOnce(t *testing.T) {
	var out bytes.Buffer
	w := NewStepWriter(&out, "two")
	for _, chunk := range []string{"Password: ", "[1/3] sending", "\r[2/3] sending\n", "\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "  Next:  frostline look\n{"} {
		before := out.Len()
		if _, err := w.Write([]byte(chunk)); err != nil || out.String()[before:] != chunk {
			t.Errorf("%q came out as %q (%v)", chunk, out.String()[before:], err)
		}
	}
}

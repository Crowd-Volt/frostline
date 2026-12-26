package answer

import (
	"bytes"
	"cmp"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/api/wire"
)

// shownAnswer is a recorded answer (testdata/answers, the longest good ones of the rounds with real agents) as the command prints it.
func shownAnswer(t *testing.T, name string, a *Writer) (whole, shown []byte) {
	t.Helper()
	whole, err := os.ReadFile(filepath.Join("testdata", "answers", name+".json")) //nolint:gosec // the test's own data
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	a.Out = &out
	for _, part := range [][]byte{whole[:7], whole[7:]} { // however it is written
		if n, err := a.Write(part); err != nil || n != len(part) {
			t.Fatal(n, err)
		}
	}
	a.Flush()
	return whole, out.Bytes()
}

func object(t *testing.T, text []byte) map[string]any {
	t.Helper()
	var fields map[string]any
	if err := json.Unmarshal(text, &fields); err != nil {
		t.Fatalf("%v: %.200s", err, text)
	}
	return fields
}

// A good answer to a command that an agent typed is under 600 characters (an autopsy under 4,000, its finding first), and each field that is left has its old name, place
// and value.
func TestATypedCommandIsAnsweredInShort(t *testing.T) {
	for name, c := range map[string]struct {
		holds   map[string]string
		command string
		begins  string
		limit   int
	}{
		"up": {command: "up", begins: `{"ok":true,"state":"ready","app":{`, holds: map[string]string{
			"next": "frostline --device DEV look", "end": "frostline --device DEV down", "full": "frostline --device DEV status --verbose"}},
		"rn-up": {command: "rn up", begins: `{"ok":true,"state":"ready","app":{`, holds: map[string]string{
			"next": "frostline --device DEV look", "end": "frostline --device DEV down", "full": "frostline --device DEV status --verbose"}},
		"status-ready": {command: "status", begins: `{"ok":true,"state":"ready","app":{`, holds: map[string]string{
			"next": "frostline --device DEV look", "end": "frostline --device DEV down", "full": "frostline --device DEV status --verbose"}},
		"status-ended": {command: "status", begins: `{"ok":true,"state":"ended","app":{`, holds: map[string]string{
			"full": "frostline --device DEV status --verbose"}},
		"down": {command: "down", begins: `{"ok":true,"state":"ended","session":"`, holds: map[string]string{
			"full": "frostline run show SESSION --json"}},
		"autopsy": {command: "autopsy", begins: `{"ok":true,"verdict":{"kind":"abort",`, limit: 4000, holds: map[string]string{
			"next": "frostline logs --run last --native --grep dyld", "full": "frostline autopsy --run add-warm-1798155950-457580 --verbose"}},
	} {
		t.Run(name, func(t *testing.T) {
			raw, shown := shownAnswer(t, name, &Writer{command: c.command, short: true})
			if len(shown) >= cmp.Or(c.limit, 600) || !strings.HasPrefix(string(shown), c.begins) {
				t.Errorf("%d characters: %s", len(shown), shown)
			}
			whole, short := object(t, raw), object(t, shown)
			device, _ := whole["device"].(string)
			if device == "" {
				device = "solo"
			}
			session, _ := whole["session"].(string)
			for _, key := range []string{"next", "end", "full"} {
				want := strings.NewReplacer("DEV", device, "SESSION", session).Replace(c.holds[key])
				if got, _ := short[key].(string); got != want {
					t.Errorf("%s is %q, want %q", key, got, want)
				}
				delete(short, key)
			}
			for part := range partsOf {
				kept, _ := short[part].(map[string]any)
				its, _ := whole[part].(map[string]any)
				for key, value := range kept {
					if !reflect.DeepEqual(value, its[key]) {
						t.Errorf("%s.%s is %v, was %v", part, key, value, its[key])
					}
				}
				delete(short, part)
			}
			for key, value := range short {
				if !reflect.DeepEqual(value, whole[key]) {
					t.Errorf("%s is %v, was %v", key, value, whole[key])
				}
			}
		})
	}
}

// Everybody else gets every field, the result first: a script that reads an answer by name reads what it always did.
func TestAnAnswerKeepsEveryField(t *testing.T) {
	for name, command := range map[string]string{"up": "up", "rn-up": "rn up", "status-ready": "status", "status-ended": "status", "down": "down", "autopsy": "autopsy"} {
		whole, shown := shownAnswer(t, name, &Writer{command: command})
		if len(whole) != len(shown) || !reflect.DeepEqual(object(t, whole), object(t, shown)) {
			t.Errorf("%s: %d characters became %d", name, len(whole), len(shown))
		}
		if !strings.HasPrefix(string(shown), `{"ok":true,"state":`) && !strings.HasPrefix(string(shown), `{"ok":true,"verdict":`) {
			t.Errorf("%s begins %.80s", name, shown)
		}
	}
}

// What an answer says besides the usual is never left out: a failure stays whole, and so does a field the short form does not know.
func TestAShortAnswerLosesNoNews(t *testing.T) {
	show := func(line string) string {
		var out bytes.Buffer
		a := &Writer{Out: &out, command: "up", device: "ada", short: true}
		_, _ = a.Write([]byte(line))
		a.Flush()
		return out.String()
	}
	for line, want := range map[string]string{
		`{"boot":{"t0":1},"message":"why","error":"launch-failed","ok":false,"next":"frostline autopsy"}` + "\n": `{"ok":false,"error":"launch-failed","message":"why","next":"frostline autopsy","boot":{"t0":1}}` + "\n",
		`{"build":{"same":false},"boot":{},"ok":true,"warnings":["a cache"],"device":"a b","moved":null}` + "\n": `{"ok":true,"device":"a b","build":{"same":false},"warnings":["a cache"],"next":"frostline --device 'a b' look",` +
			`"end":"frostline --device 'a b' down","full":"frostline --device 'a b' status --verbose"}` + "\n",
		`{"ok":true,"next":"its own","n":1e3}` + "\n": `{"ok":true,"next":"its own","n":1e3,"end":"frostline --device ada down","full":"frostline --device ada status --verbose"}` + "\n",
		`{"ok":true,"frame_budget":{"active":true,"throttled_ms":9},"limits_hit":2,"next":"x"}` + "\n": `{"ok":true,"frame_budget":{"active":true,"throttled_ms":9},"limits_hit":2,"next":"x",` +
			`"end":"frostline --device ada down","full":"frostline --device ada status --verbose"}` + "\n",
		`{"ok":true,"rn_session":"still-ending"}` + "\n": `{"ok":true,"rn_session":"still-ending","next":"frostline --device ada look",` +
			`"end":"frostline --device ada down","full":"frostline --device ada status --verbose"}` + "\n",
		`{"ok":true,"already":true,"ends_with_session":"it does"}` + "\n": `{"ok":true,"already":true,"ends_with_session":"it does",` +
			`"next":"frostline --device ada look","full":"frostline --device ada status --verbose"}` + "\n",
		`{"ok":true,"already":true}` + "\n":            `{"ok":true,"already":true,"next":"frostline --device ada look","full":"frostline --device ada status --verbose"}` + "\n", // it ran before: whose it is, the answer does not say
		"usage: frostline up\n  NAME":                  "usage: frostline up\n  NAME",
		"{\"ok\":true} {\"ok\":true}\n[1]\n{\"a\":}\n": "{\"ok\":true} {\"ok\":true}\n[1]\n{\"a\":}\n",
	} {
		if got := show(line); got != want {
			t.Errorf("%s\ngot  %s\nwant %s", line, got, want)
		}
	}
}

// A status shows how to end the phone only where it is the asking agent's own.
func TestNobodyIsShownHowToEndAPhoneOfAnother(t *testing.T) {
	for line, ends := range map[string]bool{`{"ok":true,"state":"ready","mine":true}`: true, `{"ok":true,"state":"ready","mine":false}`: false, `{"ok":true,"state":"ready"}`: false} {
		a := &Writer{command: "status", device: "ada", short: true}
		if shown := string(a.shown([]byte(line))); strings.Contains(shown, "frostline --device ada down") != ends {
			t.Errorf("%s: %s", line, shown)
		}
	}
}

// An answer that comes before the command ends is passed on at once: a keeper of `rn up` answers and stays.
func TestAnAnswerIsPassedOnAsItComes(t *testing.T) {
	var out bytes.Buffer
	a := &Writer{Out: &out, command: "rn up"}
	_, _ = a.Write([]byte("{\"state\":\"ready\",\"ok\":true}\n{\"sta"))
	if out.String() != "{\"ok\":true,\"state\":\"ready\"}\n" {
		t.Fatalf("%q", out.String())
	}
}

// Only the commands with a long answer have a writer.
func TestWhichAnswersAreWritten(t *testing.T) {
	for words, want := range map[string]string{"up X": "up", "rn up .": "rn up", "status": "status", "down": "down", "rn down": "rn down",
		"rn status": "", "look": "", "": "", "device list": ""} {
		a := For(new(bytes.Buffer), strings.Fields(words), wire.DeviceID("ada"), true)
		if (a == nil) != (want == "") || a != nil && (a.command != want || a.device != "ada" || !a.short) {
			t.Errorf("%q: %+v", words, a)
		}
	}
}

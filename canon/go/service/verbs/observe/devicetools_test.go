package observeverbs

import (
	"io"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

func toolDevice(answers map[string]string) *fakeDevice {
	return &fakeDevice{session: ports.URLSession{ID: "s1", BundleID: "org.example.toy", Name: "Toy"}, answers: answers}
}

func TestClipboardReadAnswersTheTextTypesAndChangeCount(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"pasteboard-read": `{"status":"ok","text":"invite/42","text_bytes":9,"truncated":false,` +
		`"types":["public.utf8-plain-text"],"has_strings":true,"has_urls":false,"has_images":false,"change_count":3}`})
	got := newRig(device).serve(t, "device clipboard", `{}`)
	if !got.flag("ok") || got.str("text") != "invite/42" || string(got.body["change_count"]) != "3" || got.flag("truncated") ||
		string(got.body["types"]) != `["public.utf8-plain-text"]` || !got.flag("has_strings") || got.code != 0 {
		t.Fatalf("answer %s", got.stdout)
	}
	if len(device.asked) != 1 || device.asked[0] != "pasteboard-read 1007000" {
		t.Fatalf("asked %q", device.asked)
	}
	empty := newRig(toolDevice(map[string]string{"pasteboard-read": `{"status":"ok","text":null,"types":[],"change_count":0}`})).
		serve(t, "device clipboard", `{}`)
	if !empty.flag("ok") || string(empty.body["text"]) != "null" {
		t.Fatalf("an empty clipboard: %s", empty.stdout)
	}
}

func TestClipboardReadBoundsWhatTheAppWrote(t *testing.T) {
	t.Parallel()
	long := strings.Repeat("é", clipboardTextMax) // two bytes each: twice the limit
	types := `["` + strings.Repeat("t", 500) + `"` + strings.Repeat(`,"x"`, 40) + `]`
	device := toolDevice(map[string]string{"pasteboard-read": `{"status":"ok","text":"` + long + `","types":` + types + `,"change_count":1}`})
	got := newRig(device).serve(t, "device clipboard", `{}`)
	text := got.str("text")
	if len(text) > clipboardTextMax || len(text) < clipboardTextMax-1 || !strings.HasPrefix(long, text) || !got.flag("truncated") {
		t.Fatalf("text %d bytes, truncated %v", len(text), got.flag("truncated"))
	}
	kept := got.list("types")
	if len(kept) != clipboardTypesMax || len(kept[0]) != clipboardTypeMax {
		t.Fatalf("types %d, first %d bytes", len(kept), len(kept[0]))
	}
}

func TestClipboardSetSendsItsLengthAndNeverRepeatsTheText(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"pasteboard-write": `{"status":"ok","change_count":4}`})
	got := newRig(device).serve(t, "device clipboard", `{"set":"otp 123456\nline two"}`)
	if !got.flag("ok") || !got.flag("set") || string(got.body["bytes"]) != "19" || string(got.body["change_count"]) != "4" {
		t.Fatalf("answer %s", got.stdout)
	}
	if strings.Contains(got.stdout, "123456") || got.body["text"] != nil {
		t.Fatalf("the reply repeats the text: %s", got.stdout)
	}
	if len(device.asked) != 1 || device.asked[0] != "pasteboard-write 1007000\n19\notp 123456\nline two" {
		t.Fatalf("asked %q", device.asked)
	}
	cleared := toolDevice(map[string]string{"pasteboard-write": `{"status":"ok","change_count":5}`})
	if got := newRig(cleared).serve(t, "device clipboard", `{"set":""}`); !got.flag("ok") || cleared.asked[0] != "pasteboard-write 1007000\n0\n" {
		t.Fatalf("an empty --set empties it: %s asked %q", got.stdout, cleared.asked)
	}
}

func TestClipboardSetDashReadsOneLineOfStdin(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"pasteboard-write": `{"status":"ok","change_count":1}`})
	rig := newRig(device)
	rig.stdin = strings.NewReader("s3cret\r\nnot this\n")
	got := rig.serve(t, "device clipboard", `{"set":"-"}`)
	if !got.flag("ok") || device.asked[0] != "pasteboard-write 1007000\n6\ns3cret" {
		t.Fatalf("answer %s asked %q", got.stdout, device.asked)
	}
	none := toolDevice(nil)
	if got := newRig(none).serve(t, "device clipboard", `{"set":"-"}`); got.flag("ok") || got.code != 2 || len(none.asked) != 0 {
		t.Fatalf("--set - with no stdin: %s", got.stdout)
	}
}

func TestClipboardSetRefusesWhatIsNotShortTextBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for name, set := range map[string]string{"too long": strings.Repeat("a", clipboardSetMax+1), "a NUL": "a\\u0000b"} {
		device := toolDevice(nil)
		got := newRig(device).serve(t, "device clipboard", `{"set":"`+set+`"}`)
		if got.flag("ok") || got.code != 2 || len(device.asked) != 0 || !strings.Contains(got.str("message"), "8000 bytes") {
			t.Errorf("%s: %s (asked %d)", name, got.stdout, len(device.asked))
		}
	}
	device := toolDevice(nil)
	rig := newRig(device)
	rig.stdin = strings.NewReader(strings.Repeat("b", clipboardSetMax+5) + "\n")
	if got := rig.serve(t, "device clipboard", `{"set":"-"}`); got.flag("ok") || len(device.asked) != 0 {
		t.Fatalf("a long stdin line: %s", got.stdout)
	}
}

// countingReader is stdin that says how much was read from it.
type countingReader struct {
	r    io.Reader
	read int
}

func (c *countingReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.read += n
	return n, err
}

func TestClipboardSetDashReadsAtMostTheCapFromStdin(t *testing.T) {
	t.Parallel()
	device := toolDevice(nil)
	rig := newRig(device)
	stdin := &countingReader{r: strings.NewReader(strings.Repeat("c", 1<<20))} // 1 MiB and no newline
	rig.stdin = stdin
	if got := rig.serve(t, "device clipboard", `{"set":"-"}`); got.flag("ok") || got.code != 2 || len(device.asked) != 0 {
		t.Fatalf("a 1 MiB stdin line: %s", got.stdout)
	}
	if stdin.read > clipboardSetMax+2 {
		t.Fatalf("read %d bytes of stdin, want at most %d", stdin.read, clipboardSetMax+2)
	}
}

func TestClipboardReadPrintsTheTextToAPerson(t *testing.T) {
	t.Parallel()
	cases := map[string]struct{ answer, want string }{
		"text": {`{"status":"ok","text":"otp 123456","text_bytes":10,"truncated":false,"types":["public.utf8-plain-text"]}`, "otp 123456\n"},
		// the app's text cannot move the terminal: its escape is shown, not sent
		"escape": {`{"status":"ok","text":"a\u001b[2Jb","text_bytes":6,"truncated":false,"types":["public.utf8-plain-text"]}`, "a\\u001b[2Jb\n"},
		"cut": {`{"status":"ok","text":"xy","text_bytes":70000,"truncated":true,"types":["public.utf8-plain-text"]}`,
			"xy\n(cut at 64 KiB of 70000 bytes)\n"},
		"image only": {`{"status":"ok","text":null,"types":["public.png"],"has_images":true}`, "✓ device clipboard holds no text (types: public.png)\n"},
		"empty":      {`{"status":"ok","text":null,"types":[]}`, "✓ device clipboard is empty\n"},
		// an 8-bit CSI, a carriage return and a right-to-left override cannot move or reorder the terminal either
		"c1":  {`{"status":"ok","text":"a\u009b2Jb","text_bytes":5,"truncated":false,"types":[]}`, "a\\u009b2Jb\n"},
		"cr":  {`{"status":"ok","text":"paid\rDUE","text_bytes":8,"truncated":false,"types":[]}`, "paid\\u000dDUE\n"},
		"rlo": {`{"status":"ok","text":"a\u202eb","text_bytes":5,"truncated":false,"types":[]}`, "a\\u202eb\n"},
		"type names": {`{"status":"ok","text":null,"types":["public.\u001b[2Jpng"],"has_images":true}`,
			"✓ device clipboard holds no text (types: public.\\u001b[2Jpng)\n"},
	}
	for name, c := range cases {
		if got := newRig(toolDevice(map[string]string{"pasteboard-read": c.answer})).serveHuman(t, "device clipboard", `{}`); got != c.want {
			t.Errorf("%s: printed %q, want %q", name, got, c.want)
		}
	}
	set := toolDevice(map[string]string{"pasteboard-write": `{"status":"ok","change_count":2}`})
	if got := newRig(set).serveHuman(t, "device clipboard", `{"set":"hidden"}`); got != "✓ device clipboard\n" {
		t.Fatalf("a set printed %q: it never repeats the text", got)
	}
}

// The observer's time for a clipboard command counts from once the device is open: opening it does not use it up.
func TestClipboardDeadlineCountsFromTheOpenDevice(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"pasteboard-read": `{"status":"ok","text":"x","types":[]}`})
	rig := newRig(device)
	rig.openTakes = 3 * time.Second
	rig.serve(t, "device clipboard", `{}`)
	if len(device.asked) != 1 || device.asked[0] != "pasteboard-read 1010000" { // opened at 1003 s, plus clipboardExpiry
		t.Fatalf("asked %q", device.asked)
	}
}

// A clipboard command the app's main thread took after its deadline says so, never that the observer is not running, and
// whether it may have taken effect.
func TestLateClipboardCommandSaysItExpired(t *testing.T) {
	t.Parallel()
	read := toolDevice(map[string]string{"pasteboard-read": `{"n":1,"status":"expired","ran":false}`})
	got := newRig(read).serve(t, "device clipboard", `{}`)
	if got.flag("ok") || got.str("error") != "timeout" || !strings.Contains(got.str("message"), "nothing was done") ||
		got.body["text"] != nil || got.str("next") != "frostline --device d1 wait --still" || !strings.Contains(got.str("hint"), "try again") {
		t.Fatalf("an expired read: %s", got.stdout)
	}
	set := toolDevice(map[string]string{"pasteboard-write": `{"n":1,"status":"expired","ran":true}`})
	got = newRig(set).serve(t, "device clipboard", `{"set":"hidden"}`)
	if got.flag("ok") || got.str("error") != "timeout" || !strings.Contains(got.str("message"), "may have taken effect") ||
		strings.Contains(got.stdout, "hidden") {
		t.Fatalf("a set that ran late: %s", got.stdout)
	}
}

// A clipboard command the main thread had not finished when the core stopped waiting says what became of it.
func TestStalledClipboardCommandSaysWhatBecameOfIt(t *testing.T) {
	t.Parallel()
	for state, want := range map[string]string{"walking": "may have taken effect", "queued": "nothing was done", "blocked": "nothing was done",
		"no-pickup": "not running"} {
		device := toolDevice(nil)
		device.askErr = &ports.ReadError{Kind: ports.ReadStalled, State: state, WaitedMS: 8000}
		got := newRig(device).serve(t, "device clipboard", `{"set":"hidden"}`)
		if got.flag("ok") || got.str("error") != "timeout" || !strings.Contains(got.str("message"), want) || got.str("read_state") != state {
			t.Errorf("%s: %s", state, got.stdout)
		}
	}
	shake := toolDevice(nil) // not an expiring command: the read's own wording
	shake.askErr = &ports.ReadError{Kind: ports.ReadStalled, State: "walking", WaitedMS: 8000}
	if got := newRig(shake).serve(t, "device shake", `{}`); strings.Contains(got.str("message"), "taken effect") {
		t.Fatalf("a shake: %s", got.stdout)
	}
}

func TestClipboardAnswerWithoutAStatusIsNotOk(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"pasteboard-read": `{"text":"x","types":[]}`})
	if got := newRig(device).serve(t, "device clipboard", `{}`); got.flag("ok") || got.str("error") != "unsupported" || got.body["text"] != nil {
		t.Fatalf("an answer with no status: %s", got.stdout)
	}
}

func TestShakeSendsTheMotionAndSaysHow(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"shake": `{"status":"ok","route":"motion-event"}`})
	got := newRig(device).serve(t, "device shake", `{}`)
	if !got.flag("ok") || !got.flag("shaken") || got.str("route") != "motion-event" || device.asked[0] != "shake " {
		t.Fatalf("answer %s asked %q", got.stdout, device.asked)
	}
}

func TestDeviceToolsMapTheObserversRefusals(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ verb, args, command, answer, class string }{
		{"device shake", `{}`, "shake", `{"status":"unsupported"}`, "unsupported"},
		{"device shake", `{}`, "shake", `{"status":"disabled"}`, "unsupported"},
		{"device clipboard", `{}`, "pasteboard-read", `not json`, "unsupported"},
		{"device clipboard", `{"set":"x"}`, "pasteboard-write", `{"status":"length-mismatch"}`, "device-failed"},
	} {
		got := newRig(toolDevice(map[string]string{tc.command: tc.answer})).serve(t, tc.verb, tc.args)
		if got.flag("ok") || got.str("error") != tc.class {
			t.Errorf("%s %s answered %s: %s", tc.verb, tc.answer, tc.class, got.stdout)
		}
	}
	between := toolDevice(nil)
	between.askErr = &ports.ReadError{Kind: ports.ReadNoTarget}
	if got := newRig(between).serve(t, "device shake", `{}`); got.str("error") != "gone" || !strings.Contains(got.str("message"), "app under test is not running") {
		t.Fatalf("no app under test: %s", got.stdout)
	}
	gone := toolDevice(nil)
	gone.exited = true
	if got := newRig(gone).serve(t, "device shake", `{}`); got.str("error") != "gone" || len(gone.asked) != 0 {
		t.Fatalf("an exited app: %s asked %q", got.stdout, gone.asked)
	}
}

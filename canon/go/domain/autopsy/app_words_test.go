package autopsy

import (
	"bytes"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"
)

var rxQuoted = regexp.MustCompile(`"(?:[^"\\]|\\.)*"`)

// logFolder is a run folder of several logs held in memory, by their names.
type logFolder map[string]string

func (logFolder) Label() string    { return "" }
func (logFolder) Identity() string { return "mem" }
func (f logFolder) Dir(rel string) ([]Entry, bool) {
	list := make([]Entry, 0, len(f))
	for name := range f {
		list = append(list, Entry{Name: name, Regular: true})
	}
	slices.SortFunc(list, func(a, b Entry) int { return strings.Compare(a.Name, b.Name) })
	return list, rel == ""
}

func (f logFolder) Open(rel string) (File, Refusal) {
	text, there := f[rel]
	if !there {
		return nil, Refusal{}
	}
	return memFile{bytes.NewReader([]byte(text))}, Refusal{}
}

// Whatever name or words a log brings stand in quotation marks in what we say, unless it is one plain name, and a long name is cut.
func TestWordsFromTheLogAreQuotedInOurSentences(t *testing.T) {
	t.Parallel()
	const several = "a name of `several` words"
	one := strings.ReplaceAll(several, " ", "\u2800") // one word for a pattern
	report := func(process, image, symbol string) string {
		return "Process:  " + process + " [41]\nException Type:  EXC_BREAKPOINT (SIGTRAP)\nThread 0 Crashed:\n0   " + image + "   0x0000000100001108   " + symbol + "\n"
	}
	stop := "* thread #1, stop reason = signal SIGABRT\n  * frame #0: 0x0000000100001108 "
	out := func(log string) logFolder { return logFolder{"stderr.log": appLaunched + log + trapEnd} }
	// a log of its own for each program: its name is the program's
	of := func(log string) logFolder { return logFolder{"stderr.log": "\n", one + ".stderr": log} }
	const controller = "/runs/app-h85-I-20261223T100000Z-0a1b2c"
	// a line that counts only in the runner's own log
	runners := func(log string) logFolder {
		return logFolder{"run/launch.stdout": `{"installed":true,"controller":"` + controller + `"}` + "\n", "app.stderr": log}
	}
	field := `{"nodes":[{"type":"UITextField","label":"` + several + `","focused":true,"frame":[0,0,10,10],"id":"a"}]}`
	for name, c := range map[string]struct {
		run  logFolder
		said string // of the sentence that brings the words
	}{
		"the caller of an abort":         {out("frostline-abort pid=41 caller=" + one + "\n"), "app aborted (SIGABRT) in "},
		"the image of an abort's caller": {out("frostline-abort pid=41 caller=" + one + "+0x1\n"), "app aborted (SIGABRT) in "},
		"who aborted":                    {of("frostline-abort pid=77 caller=main+0x1\n"), " aborted (SIGABRT) in main+0x1."},
		"a crash report's process":       {out(report(several, "Mine", "main + 12")), " crashed with SIGTRAP at main + 12 (Mine)."},
		"a crash report's image":         {out(report("Mine", one, "main + 12")), "Mine crashed with SIGTRAP at main + 12 ("},
		"a crash report's symbol":        {out(report("Mine", "Mine", several)), "Mine crashed with SIGTRAP at "},
		"a symbol in a library of iOS":   {out(report("Mine", "Foundation", several)), "Top faulting frame is inside runtime library Foundation ("},
		"a debugger's frame":             {out(stop + "Mine`" + strings.ReplaceAll(several, "`", "'") + "\n"), "app aborted with SIGABRT at "},
		"a debugger's image":             {out(stop + strings.ReplaceAll(one, "`", "'") + "`main + 12\n"), "app aborted with SIGABRT at main ("},
		"another debugger's image": {out("Program received signal SIGABRT, Aborted.\n#0  0x0000000100001108 in main () from " + one + "\n"),
			"app aborted with SIGABRT at main ("},
		"the program of a fault": {logFolder{"stderr.log": appLaunched + strings.ReplaceAll(trapLines, "exe=mldr", "exe="+one) + trapEnd}, " crashed with SIGTRAP in a call from "},
		"the image of a fault":   {out(strings.ReplaceAll(trapLines, "image=EndsEarly", "image="+one)), "app crashed with SIGTRAP in a call from "},
		"a fatal error":          {logFolder{"stderr.log": "Fatal error: " + several + "\n"}, "app fatal error: "},
		"a script's error":       {logFolder{"stderr.log": "Unhandled JS Exception: " + several + "\n"}, "app fatal error: "},
		"a launcher's word":      {logFolder{"stderr.log": "linux-display fatal " + one + "\n"}, "DisplayHost fatal error: "},
		"who had a fatal error":  {of("Fatal error: no\n"), ` fatal error: "Fatal error: no"`},
		"who exited":             {of("darling: exit-trace status=9 tid=7 pc=0x1\n"), " exited with "},
		"who got a signal":       {out("SIG9 t=1 sender_pid=0 sender_tid=0 sender_comm=x x target_pid=41 target_comm=" + one + " code=-2\n"), "terminated "},
		"who hit a limit":        {runners("frostline-limit-hit name=live-scenes proc=" + one + " value=9 limit=8 action=refused\n"), "Run hit Frostline limit live-scenes (9/8, action=refused) in "},
		"a daemon in a loop":     {runners(strings.Repeat("linux-display daemon-spawn tag="+one+" pid=9\n", 4)), "entered a crash-loop"},
		"the log of a plan":      {of("input plan 7 timed out\n"), "injected input plan timed out ("},
		"the log of a stage":     {of("linux-display bootstrap-stage image pid=30 waited=30 status=8500 killed=0\n"), "A bootstrap-stage line ("},
		"the focused field":      {logFolder{"stderr.log": appLaunched, "ui-tree.json": field}, "focused="},
	} {
		now := time.Unix(0, 0)
		source := &Source{Run: c.run, Session: NewObj("state", "ready", "ui", name == "the focused field"), Name: "r", ControllerParent: "/runs",
			OpenCtl: func(string) (Folder, ControllerStep) { return c.run, ControllerFound }}
		answer := Analyze(source,
			Options{Now: func() time.Time { return now }, Seconds: 60})
		said := []string{answer.Obj("verdict").Str("summary"), answer.Obj("hints").Str("rationale")}
		for _, a := range answer.Obj("hints").List("next_actions") {
			said = append(said, asObj(a).Str("action"))
		}
		said = append(said, RenderHuman(answer)...)
		brought := false
		for _, s := range said {
			flat := strings.NewReplacer("\u2800", " ", `\u2800`, " ").Replace(s)
			brought = brought || strings.Contains(s, c.said) && strings.Contains(flat, "a name of")
			if strings.Contains(rxQuoted.ReplaceAllString(flat, "Q"), "a name of") {
				t.Errorf("%s stands without quotation marks: %.300q", name, s)
			}
		}
		if !brought {
			t.Errorf("%s: no sentence says %q with the words: %.300q", name, c.said, said)
		}
	}
	if long := placeName(strings.Repeat("s", 121)); long != quotedLetters(121) {
		t.Errorf("a place of 121 letters: %q", long)
	}
	if long := placeName(strings.Repeat("s", 5000)); long != quotedLetters(160) {
		t.Errorf("a place of 5,000 letters has %d", len(long))
	}
}

func quotedLetters(n int) string { return `"` + strings.Repeat("s", n) + `"` }

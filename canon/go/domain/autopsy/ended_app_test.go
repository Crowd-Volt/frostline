package autopsy

import (
	"bytes"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

// What the core and the launcher write when an app ends by a trap inside Apple's shared cache, shortened: Swift's own errors
// (a force-unwrapped nil, a fatalError) all end so, two calls below the app's own code.
const (
	appLaunched = "linux-display launched actual-child pid=41 mono_us=0\n"
	nilWords    = "EndsEarly/App.swift:14: Fatal error: Unexpectedly found nil while unwrapping an Optional value\n"
	trapLines   = "darling: native-fault tid=41 signal=5 code=1 pc=0x19802594C lr=0x19802594C x0=0x3 sp=0x1 fp=0x2 mono_us=1\n" +
		"darling: native-fault-registers tid=41 first=0 values=3000CDDE0,607,607,0 mono_us=2\n" +
		"darling: native-fault-frame tid=41 frame=0 fp=0xFFFFFB620 lr=0x1980254BC mono_us=3\n" +
		"darling: native-fault-addr tid=41 pid=41 signal=5 code=1 addr=0x19802594C exe=mldr mono_us=4\n" +
		"darling: native-fault-symbol tid=41 what=pc addr=0x19802594C image=dyld_sim_shared_cache_arm64 offset=0x1802594C path=/c mono_us=5\n" +
		"darling: native-fault-symbol tid=41 what=f0 addr=0x1980254BC image=dyld_sim_shared_cache_arm64 offset=0x180254BC path=/c mono_us=6\n" +
		"darling: native-fault-symbol tid=41 what=f1 addr=0x100001440 image=EndsEarly offset=0x1440 path=/a/EndsEarly mono_us=7\n"
	trapEnd = "linux-display real-child pid=41 waited=41 status=85 mono_us=8\n" +
		"linux-display bootstrap-stage image pid=30 waited=30 status=8500 killed=0 mono_us=9\n"
)

func autopsyOf(log string, session *Obj, extra ...Folder) *Obj {
	now := time.Unix(0, 0)
	return Analyze(&Source{Run: memLog(log), Session: session, Name: "r", Opened: extra}, Options{Now: func() time.Time { return now }, Seconds: 60})
}

// The first line of a crash is the app's own words and its own nearest call: never the program every process of the phone runs in
// (mldr), never only an offset in Apple's shared cache, and nothing about the stage that ended with the app.
func TestACrashIsToldInTheAppsOwnWords(t *testing.T) {
	t.Parallel()
	ended := NewObj("state", "ready", "ui", false)
	far := strings.Repeat("a line of the app\n", crashWords)
	for name, c := range map[string]struct{ log, summary, reason string }{
		"Swift says why": {appLaunched + nilWords + trapLines + trapEnd,
			`The app wrote "` + strings.TrimSpace(nilWords) + `" and then crashed with SIGTRAP in a call from EndsEarly+0x1440.`, strings.TrimSpace(nilWords)},
		"no words": {appLaunched + trapLines + trapEnd, "app crashed with SIGTRAP in a call from EndsEarly+0x1440.", ""},
		"words long before it are not about it": {appLaunched + "Unhandled JS Exception: a picture did not load\n" + far + trapLines + trapEnd,
			"app crashed with SIGTRAP in a call from EndsEarly+0x1440.", ""},
		"the last words before it count": {appLaunched + "Unhandled JS Exception: a picture did not load\n" + far + nilWords + trapLines + trapEnd,
			`The app wrote "` + strings.TrimSpace(nilWords) + `" and then crashed with SIGTRAP in a call from EndsEarly+0x1440.`, strings.TrimSpace(nilWords)},
		"in its own code": {appLaunched + strings.ReplaceAll(strings.ReplaceAll(trapLines, "dyld_sim_shared_cache_arm64", "EndsEarly"), "0x1802594C", "0x735E4") + trapEnd,
			"app crashed with SIGTRAP at EndsEarly+0x735e4.", ""},
		"no call of its own": {appLaunched + strings.ReplaceAll(trapLines, "image=EndsEarly", "image=anon") + trapEnd,
			"app crashed with SIGTRAP at dyld_sim_shared_cache_arm64+0x1802594c.", ""},
		"words after it are not about it": {appLaunched + trapLines + nilWords + trapEnd, "app crashed with SIGTRAP in a call from EndsEarly+0x1440.", ""},
		"words with an escape and a quote": {appLaunched + "Fatal error: one\x1btwo \"three\"\n" + trapLines + trapEnd,
			`The app wrote "Fatal error: one\x1btwo \"three\"" and then crashed with SIGTRAP in a call from EndsEarly+0x1440.`, "Fatal error: one\x1btwo \"three\""},
		"words of 200 letters": {appLaunched + "Fatal error: " + strings.Repeat("a", 187) + "\n" + trapLines + trapEnd,
			`The app wrote "Fatal error: ` + strings.Repeat("a", 147) + `" and then crashed with SIGTRAP in a call from EndsEarly+0x1440.`, "Fatal error: " + strings.Repeat("a", 187)},
		"another process of the phone": {appLaunched + nilWords + strings.ReplaceAll(trapLines, "id=41", "id=77"),
			"mldr crashed with SIGTRAP in a call from EndsEarly+0x1440.", ""},
	} {
		v := autopsyOf(c.log, ended).Obj("verdict")
		if reason, _ := v.Get("abort_reason").(string); v.Str("summary") != c.summary || reason != c.reason || v.Str("kind") != "crash" {
			t.Errorf("%s: %q, reason %q, kind %q", name, v.Str("summary"), reason, v.Str("kind"))
		}
	}
}

// The report names the line with the app's words beside the crash's own.
func TestACrashNamesTheLineWithTheWords(t *testing.T) {
	t.Parallel()
	text := strings.Join(RenderHuman(autopsyOf(appLaunched+nilWords+trapLines+trapEnd, NewObj("state", "ready", "ui", false))), "\n")
	if !strings.Contains(text, "[stderr.log:2, stderr.log:3") {
		t.Errorf("%s", text)
	}
}

// A program's name that is not plain stands in quotes and is cut.
func TestAProgramsNameIsQuotedWhenItIsNotPlain(t *testing.T) {
	t.Parallel()
	for name, want := range map[string]string{
		"EndsEarly":               "EndsEarly",
		"a.b_c+d-1":               "a.b_c+d-1",
		strings.Repeat("n", 64):   strings.Repeat("n", 64),
		"Expo Go":                 `"Expo Go"`,
		"a\u2800(b).:`c`":         "\"a\u2800(b).:`c`\"",
		"a\"b\\":                  `"a\"b\\"`,
		strings.Repeat("n", 5000): `"` + strings.Repeat("n", 64) + `..."`,
		"plain\n":                 `"plain\n"`,
	} {
		if got := ownFrameLabel([]value{NewObj("image", name, "offset", "0x18")}); got != " at "+want+"+0x18" {
			t.Errorf("%.40q: %.120s", name, got)
		}
	}
	// the list of the calls, for a person, says it the same way
	log := appLaunched + strings.ReplaceAll(trapLines, "image=EndsEarly", "image="+strings.Repeat("n", 5000)) + trapEnd
	text := strings.Join(RenderHuman(autopsyOf(log, NewObj("state", "ready", "ui", false))), "\n")
	if !strings.Contains(text, strings.Repeat("n", 64)+`..."+0x1440`) || strings.Contains(text, strings.Repeat("n", 65)) {
		t.Errorf("the list: %.900s", text)
	}
}

// A place with a name stays the place, also inside Apple's own code: the name says more than the app's offset above it.
func TestAPlaceWithANameKeepsIt(t *testing.T) {
	t.Parallel()
	own := NewObj("image", "EndsEarly", "offset", "0x1440")
	for name, c := range map[string]struct {
		want   string
		frames []value
	}{
		"a name in the shared cache": {" at abort (dyld_sim_shared_cache_arm64)", []value{NewObj("symbol", "abort", "image", "dyld_sim_shared_cache_arm64"), own}},
		"an offset in it":            {" in a call from EndsEarly+0x1440", []value{NewObj("image", "dyld_sim_shared_cache_arm64", "offset", "0x18"), own}},
		"no image at all":            {" in a call from EndsEarly+0x1440", []value{NewObj("address", "0x18"), own}},
		"nothing is known":           {"", nil},
	} {
		if got := ownFrameLabel(c.frames); got != c.want {
			t.Errorf("%s: %q", name, got)
		}
	}
}

// A stage that ended another way than the app is still told, as the log's own claim.
func TestAStageThatEndedAnotherWayIsStillTold(t *testing.T) {
	t.Parallel()
	other := strings.Replace(trapEnd, "status=8500", "status=5a00", 1)
	if got := autopsyOf(appLaunched+trapLines+other, NewObj("state", "ready", "ui", false)).Obj("verdict").Str("summary"); !strings.Contains(got, "exit code 90") {
		t.Errorf("%q", got)
	}
}

// An app that leaves with exit status 0 while it starts did not crash, and nothing waited too long for it either.
func TestAnAppThatLeavesByItselfAtItsStartIsNoTimeout(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		exit    *Obj
		ui      any
		kind    string
		state   string
		summary string
		next    string
	}{
		"exit 0 at the start":       {NewObj("pid", int64(41), "exit_status", int64(0)), false, "exit-early", "exited", "ended by itself with exit status 0", "Look for exit()"},
		"exit 3 at the start":       {NewObj("pid", int64(41), "exit_status", int64(3)), false, "exit-nonzero", "exited", "exited with status 3", ""},
		"a signal beside a zero":    {NewObj("pid", int64(41), "exit_status", int64(0), "exit_signal", "SIGKILL"), false, "crash", "crashed", "exited with SIGKILL", ""},
		"its end is not known":      {NewObj("pid", int64(41)), false, "timeout", "hung", "timed out", ""},
		"exit 0 after a good start": {NewObj("pid", int64(41), "exit_status", int64(0)), true, "ok", "ready", "no crash", ""},
	} {
		out := autopsyOf("a line of the app\n", NewObj("state", "ready", "ui", c.ui, "app_exit", c.exit))
		if v := out.Obj("verdict"); v.Str("kind") != c.kind || !strings.Contains(v.Str("summary"), c.summary) {
			t.Errorf("%s: %q, %q", name, v.Str("kind"), v.Str("summary"))
		}
		if text := strings.Join(RenderHuman(out), "\n"); !strings.Contains(text, c.next) {
			t.Errorf("%s: no %q in\n%s", name, c.next, text)
		}
		if state := out.Obj("run").Str("state"); state != c.state {
			t.Errorf("%s: the run is %q", name, state)
		}
	}
}

// iOS 27 ends an app of its SDK that has no scenes with a trap: autopsy gives the reason that `up` gave, whichever line told it of the trap.
func TestAnAppThatIOSEndedIsToldWithApplesReason(t *testing.T) {
	t.Parallel()
	by := NewObj("why", "iOS 27 itself ended it: it has no scenes", "hint", "add them")
	for name, log := range map[string]string{"the record alone": "a line of the app\n", "the log's own lines": appLaunched + trapLines + trapEnd} {
		out := autopsyOf(log, NewObj("state", "ready", "ui", false, "app_exit", NewObj("pid", int64(41), "exit_signal", "SIGTRAP", "ended_by_ios", by)))
		if got := out.Obj("verdict").Str("summary"); !strings.HasSuffix(got, " iOS 27 itself ended it: it has no scenes.") {
			t.Errorf("%s: %q", name, got)
		}
	}
}

// An app that ended in a Go library which the phone left alone: autopsy gives the reason that `up` gave.
func TestAnAppWithAGoLibraryThatWasLeftAloneIsToldSo(t *testing.T) {
	t.Parallel()
	by := NewObj("why", "Gosum is written in Go, and this kit does not know how it was built", "hint", "update")
	out := autopsyOf("a line of the app\n", NewObj("state", "ready", "ui", false, "app_exit", NewObj("pid", int64(41), "exit_signal", "SIGSEGV", "go_refused", by)))
	if got := out.Obj("verdict").Str("summary"); !strings.HasSuffix(got, " "+by.Str("why")+".") {
		t.Errorf("%q", got)
	}
}

// A phone in use has hundreds of raw bootstrap requests in its frames folder. They are no logs: with them on the list its autopsy
// never said "ok", only that something was not read, and an app's log could be what was left out.
func TestTheRawBootstrapRequestsAreNoLogs(t *testing.T) {
	t.Parallel()
	files := map[string]string{"notes.txt": "a line\n"}
	for i := range 3 * maxScanFiles {
		files[fmt.Sprintf("bootstrap-%d.msg", i)] = "\x00\x01"
	}
	out := autopsyOf("a line of the app\n", NewObj("state", "ready", "ui", true), memFolder(files))
	if v := out.Obj("verdict"); v.Str("kind") != "ok" {
		t.Errorf("%q, %q", v.Str("kind"), v.Str("summary"))
	}
	if n, _ := out.Obj("artifacts").Get("files_skipped").(int64); n != 0 {
		t.Errorf("%d files were left out", n)
	}
	// only these: another file of that ending is read
	out = autopsyOf("a line of the app\n", NewObj("state", "ready", "ui", true), memFolder{"daemon.msg": "a line\n"})
	if n, _ := out.Obj("artifacts").Get("files_scanned").(int64); n != 2 {
		t.Errorf("%d files were read", n)
	}
}

// A healthy phone in use: hundreds of records and of marks of the commands it took, which the scan never reads, beside the two logs
// of each of its services. All that can be read is read, so its autopsy says "ok"; and a daemon's last words in the last file count.
func TestAHealthyPhoneInUseIsOK(t *testing.T) {
	t.Parallel()
	files := map[string]string{}
	for i := range 2 * maxScanFiles {
		files[fmt.Sprintf("uis-initialization-%d.json", i)] = "{}"
		files[fmt.Sprintf("frostline-text-cmd-%d.taken", i)] = ""
		files[fmt.Sprintf("frostline-text-cmd-%d.started", i)] = `{"queued_ms":1}`
	}
	const services = 60 // twice what a phone has: 120 logs and the app's own
	for i := range services {
		files[fmt.Sprintf("service%02d.stderr", i)] = "a line\n"
		files[fmt.Sprintf("service%02d.stdout", i)] = "a line\n"
	}
	ready := NewObj("state", "ready", "ui", true)
	out := autopsyOf("a line of the app\n", ready, memFolder(files))
	if v := out.Obj("verdict"); v.Str("kind") != "ok" {
		t.Errorf("%q, %q", v.Str("kind"), v.Str("summary"))
	}
	scanned, _ := out.Obj("artifacts").Get("files_scanned").(int64)
	skipped, _ := out.Obj("artifacts").Get("files_skipped").(int64)
	if scanned != 2*services+1 || skipped != 0 {
		t.Errorf("%d files were read and %d left out", scanned, skipped)
	}
	files["zz-last.txt"] = "Unimplemented syscall (451)\n"
	if n, _ := autopsyOf("a line of the app\n", ready, memFolder(files)).Obj("anomalies").Get("total_seen").(int64); n != 1 {
		t.Errorf("the last file was not read: %d anomalies", n)
	}
}

// Past the bound the answer still says that it did not read all, and never "ok".
func TestMoreLogsThanTheScanReads(t *testing.T) {
	t.Parallel()
	files := map[string]string{}
	for i := range maxScanFiles + 4 { // and the app's own log
		files[fmt.Sprintf("f%04d.log", i)] = "a line\n"
	}
	out := autopsyOf("a line of the app\n", NewObj("state", "ready", "ui", true), memFolder(files))
	if v := out.Obj("verdict"); v.Str("kind") != "unknown" || !strings.Contains(v.Str("summary"), "5 from here on were not read") {
		t.Errorf("%q, %q", v.Str("kind"), v.Str("summary"))
	}
}

// memFolder is a phone's frames folder held in memory.
type memFolder map[string]string

func (memFolder) Label() string    { return "frames" }
func (memFolder) Identity() string { return "mem-frames" }
func (m memFolder) Dir(rel string) ([]Entry, bool) {
	var list []Entry
	for name := range m {
		list = append(list, Entry{Name: name, Regular: true})
	}
	slices.SortFunc(list, func(a, b Entry) int { return strings.Compare(a.Name, b.Name) })
	return list, rel == ""
}
func (m memFolder) Open(rel string) (File, Refusal) {
	return memFile{bytes.NewReader([]byte(m[rel]))}, Refusal{}
}

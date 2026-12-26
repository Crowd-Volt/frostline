package refusal

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

func newPaths(paths ...string) func(string) bool {
	return func(path string) bool { return slices.Contains(paths, path) }
}

// Every old word answers with the caller's own command rewritten onto the new path (SURFACE-V2 section 5a).
func TestOldNamesRewriteTheCallersCommand(t *testing.T) {
	known := newPaths("test flow", "test xctest")
	for _, c := range []struct { //nolint:govet // a test table, one row per line
		argv []string
		next string
		msg  string
	}{
		{[]string{"tap-label", "Sign in", "--wait", "5"}, `frostline tap 'Sign in' --wait 5`, "tap-label is now tap"},
		{[]string{"tap-label", "Pay `id` $5"}, "frostline tap 'Pay `id` $5'", "tap-label is now tap"},
		{[]string{"tap-label", "Go", "--index", "2", "--hold", "300", "--no-wait"}, "frostline tap Go --index 2 --hold-ms 300", ""},
		{[]string{"wait-stable", "500", "--timeout", "15"}, "frostline wait --still --ms 500 --timeout 15", "wait-stable is now wait"},
		{[]string{"wait-stable"}, "frostline wait --still", ""},
		{[]string{"wait-for", "Done", "--gone"}, "frostline wait Done --gone", ""},
		{[]string{"find", "Done"}, "frostline wait Done --timeout 0", ""},
		{[]string{"find", "Done", "--wait", "3"}, "frostline wait Done --timeout 3", ""},
		{[]string{"screenshot", "x.png", "--native"}, "frostline look --out x.png --scale native", ""},
		{[]string{"screenshot", "--native", "--out", "x.png"}, "frostline look --scale native --out x.png", ""}, // the new flag on the old name
		{[]string{"screenshot", "--out=x.png"}, "frostline look --out x.png", ""},
		{[]string{"ui-tree", "--all"}, "frostline look --raw", ""},
		{[]string{"screenshot", "x.png", "--native", "--alpha"}, "frostline look --help", ""}, // --alpha has no successor: next is the help, dropped names it
		{[]string{"stats", "--seconds", "5"}, "frostline frame stats --seconds 5", ""},
		{[]string{"back"}, "frostline key back", ""},
		{[]string{"pinch", "200", "400", "2", "--no-wait"}, "frostline gesture pinch 200 400 2", ""},
		{[]string{"snapshot", "save", "w1", "Notes", "--force"}, "frostline state save w1 --app Notes --replace", "snapshot save is now state save"},
		{[]string{"snapshot", "save", "w1", "Notes", "--limit-mib", "64"}, "frostline state save --help", "snapshot save is now state save"},
		{[]string{"data", "clear", "Notes", "--keep-keychain", "--force"}, "frostline state clear --help", "data clear is now state clear"},
		{[]string{"data"}, "frostline state list", "data is now state list"},
		{[]string{"trust", "remove-root", "8ddf7ef4"}, "frostline device untrust 8ddf7ef4", "trust remove-root is now device untrust"},
		{[]string{"trust", "add-root", "ca.pem"}, "frostline device trust ca.pem", "trust add-root is now device trust"},
		{[]string{"claim", "s1"}, "frostline device claim s1", "claim is now device claim"},
		{[]string{"rotate", "landscape-left", "--wait", "2"}, "frostline device rotate --help", "rotate is now device rotate"}, // --wait has no successor
		{[]string{"ps"}, "frostline device list", "ps is now device list"},
		{[]string{"ls"}, "frostline app list", "ls is now app list"},
		{[]string{"push-file", "Notes", "a.jpg", "--to", "files"}, "frostline state push Notes a.jpg --to files", ""},
		{[]string{"devices", "--all"}, "frostline device list --all", ""},
		{[]string{"open-url", "app://x"}, "frostline device open-url app://x", ""},
		{[]string{"forward", "3000"}, "frostline net forward 3000", ""},
		{[]string{"forward", "ls"}, "frostline net status", ""},
		{[]string{"forward", "rm", "3000"}, "frostline net forward --end 3000", ""},
		{[]string{"forward", "address"}, "frostline net status", ""},
		{[]string{"serve", "token", "ls"}, "frostline token ls", ""},
		{[]string{"skill", "--install", "--dir", "d"}, "frostline mcp skill --install --dir d", ""},
		{[]string{"doctor", "--last"}, "frostline autopsy", ""},
		{[]string{"doctor", "r-123"}, "frostline autopsy --run r-123", ""},
		{[]string{"flow", "a.yaml", "--app", "X"}, "frostline test flow a.yaml --app X", ""},
		{[]string{"test", "Proj.xcodeproj", "--list"}, "frostline test xctest Proj.xcodeproj --list", ""},
		{[]string{"add", "./My.app", "--name", "My"}, "frostline app add ./My.app --name My", ""},
		{[]string{"type", "pw", "--replace", "--secret"}, "frostline type --help", ""},
		{[]string{"tap", "10", "20", "--nth", "1", "--hold", "500"}, "frostline tap 10 20 --index 1 --hold-ms 500", "--hold, --nth of tap changed"},
		{[]string{"stats", "--seconds", "5"}, "frostline frame stats --seconds 5", ""},
		{[]string{"selftest"}, "frostline doctor", ""},
	} {
		got := Rename(c.argv, known)
		if got == nil {
			t.Errorf("%q was not answered", c.argv)
			continue
		}
		if said := got.Next.Said(""); said.Next != c.next || (c.msg != "" && got.Message != c.msg) || strings.Contains(said.Hint, "pw") {
			t.Errorf("%q: next %+v message %q", c.argv, said, got.Message)
		}
	}
}

// forward allow and forward disallow had a list to keep; a forward you start is the consent now, so they have no successor.
func TestForwardAllowHasNoSuccessor(t *testing.T) {
	for _, argv := range [][]string{{"forward", "allow", "localhost:8081"}, {"forward", "disallow", "localhost:8081"}} {
		got := Rename(argv, newPaths("net forward"))
		if got == nil || got.Use != "" || !strings.Contains(got.Message, "net forward PORT") {
			t.Errorf("%q: %+v", argv, got)
		}
	}
}

// A flag with no successor makes next the new path's help and lists it; a name with no successor says so.
func TestDroppedFlagsAndRemovedNames(t *testing.T) {
	got := Rename([]string{"tap-label", "X", "--drawn"}, nil)
	if got == nil || got.Next.Said("").Next != "frostline tap --help" || !slices.Contains(got.Dropped, "--drawn was removed") {
		t.Fatalf("%+v", got)
	}
	for _, c := range []struct { //nolint:govet // a test table, one row per line
		argv    []string
		dropped string
	}{
		{[]string{"swipe", "200", "700", "200", "300", "--ease", "ease-out"}, "--ease was removed"},
		{[]string{"swipe", "200", "700", "200", "300", "--no-kick"}, "--no-kick was removed"},
		{[]string{"tap-label", "X", "--settle-timeout", "3"}, "--settle-timeout was removed"},
		{[]string{"pinch", "200", "400", "2", "--distance", "80"}, "--distance was removed"},
	} {
		if got = Rename(c.argv, nil); got == nil || !slices.Contains(got.Dropped, c.dropped) {
			t.Errorf("%q: %+v", c.argv, got)
		}
	}
	got = Rename([]string{"tap-label", "X", "--strict", "--step", "s"}, nil) // tap keeps both
	if got == nil || got.Next.Said("").Next != "frostline tap X --strict --step s" || len(got.Dropped) != 0 {
		t.Fatalf("%+v", got)
	}
	got = Rename([]string{"ocr", "--text", "x"}, nil)
	if got == nil || got.Use != "" || !strings.Contains(got.Message, "tap --text") || got.Next.Said("").Next != "frostline help" {
		t.Fatalf("%+v", got)
	}
	got = Rename([]string{"take", "out"}, nil)
	if got == nil || got.Use != "record" || got.Next.Said("").Next != "frostline record --help" {
		t.Fatalf("%+v", got)
	}
}

// §8 (d): the layer export rides a take, so motion start|stop, watch and record's own old flags each answer with the record
// command that does their job, runnable as printed.
func TestTheCaptureVerbsAnswerWithRecord(t *testing.T) {
	for _, c := range []struct {
		next string
		argv []string
	}{
		{"frostline record /tmp/take --layers --background", []string{"motion", "start"}},
		{"frostline record /tmp/take --layers --background", []string{"motion", "start", "--layers", "400", "--frames=1800", "--mb", "16"}},
		{"frostline record --stop /tmp/m", []string{"motion", "stop", "/tmp/m", "--max-mb", "128"}},
		{"frostline record /tmp/take --background --element Card --video",
			[]string{"watch", "Card", "--during", "tap Settings", "--frames", "6", "--out", "/tmp/w", "--video"}},
		{"frostline record /tmp/t --seconds 3 --layers", []string{"record", "/tmp/t", "--seconds", "3", "--motion"}},
		{"frostline record /tmp/t --seconds 3", []string{"record", "/tmp/t", "--watch-window", "--seconds", "3"}},
		{"frostline record /tmp/t --seconds 3 --video", []string{"record", "/tmp/t", "--seconds", "3", "--video-format", "mp4"}},
		{"frostline record /tmp/t --video", []string{"record", "/tmp/t", "--video-format=mkv"}},
	} {
		got := Rename(c.argv, nil)
		if got == nil || got.Use != "record" || got.Next.Said("").Next != c.next || len(got.Dropped) != 0 {
			t.Errorf("%q: %+v", c.argv, got)
		}
	}
	if got := Rename([]string{"motion"}, nil); got == nil || got.Next.Said("").Next != "frostline record --help" ||
		!strings.Contains(got.Message, "record DIR --layers") {
		t.Errorf("motion: %+v", got)
	}
	for path, now := range map[string]string{"watch": "record", "motion": "record", "take": "record"} {
		if got, ok := CodeModeRename(path); !ok || got != now {
			t.Errorf("d.%s: %q", path, got)
		}
	}
}

// Current paths, a new path's own words, and text after `--` are never read as old names.
func TestCurrentCommandsAreNotOld(t *testing.T) {
	known := newPaths("test flow", "test xctest", "doctor")
	for _, argv := range [][]string{
		{"tap", "Sign in"}, {"tap", "10", "20", "--hold-ms", "5"}, {"wait", "--still"}, {"test", "flow", "x.yaml"}, {"test", "xctest", "P"},
		{"type", "--", "--replace"}, {"state", "save", "w"}, {"look", "--out", "x.png"}, {"doctor"}, {"--json"}, nil,
	} {
		if got := Rename(argv, known); got != nil {
			t.Errorf("%q answered as old: %+v", argv, got)
		}
	}
}

// The old Code Mode names throw with their successor; a removed one without a successor says so.
func TestCodeModeRenames(t *testing.T) {
	for path, want := range map[string]string{"state.pushFile": "state.push", "forward.status": "net.status", "tapLabel": "tap",
		"fl.wait_until": "d.wait(predicate, {timeout})"} {
		if got, ok := CodeModeRename(path); !ok || got != want {
			t.Errorf("%s: %q %v", path, got, ok)
		}
	}
	if got, ok := CodeModeRename("net.record"); !ok || got != "" {
		t.Errorf("net.record: %q %v", got, ok)
	}
	if _, ok := CodeModeRename("tap"); ok {
		t.Error("tap is current")
	}
}

// Every row of the table has a ruling and a PR, and no row is answered as nothing.
func TestTableRows(t *testing.T) {
	var table struct {
		Verbs map[string]struct { //nolint:govet // a test table
			Ruling string `json:"ruling"`
			PR     *int   `json:"pr"`
		} `json:"verbs"`
	}
	if err := json.Unmarshal(schema.RemovedNames(), &table); err != nil || len(table.Verbs) < 80 {
		t.Fatalf("%v %d", err, len(table.Verbs))
	}
	for key, row := range table.Verbs {
		if strings.TrimSpace(row.Ruling) == "" || row.PR == nil {
			t.Errorf("%s needs its pr and ruling", key)
		}
		argv := strings.Fields(key)
		if placeholder(argv[len(argv)-1]) {
			argv[len(argv)-1] = "x"
		}
		if Rename(argv, nil) == nil {
			t.Errorf("%s is not answered", key)
		}
	}
}

// The common call is no old name: Rename answers it without parsing the table or allocating.
func TestRenameOfACurrentCallAllocatesNothing(t *testing.T) {
	for _, argv := range [][]string{{"tap", "Sign in", "--wait", "5"}, {"look", "--json"}, {"swipe", "1", "2", "3", "4"}} {
		if got := Rename(argv, nil); got != nil {
			t.Fatalf("%v: %+v", argv, got)
		}
		if n := testing.AllocsPerRun(100, func() { _ = Rename(argv, nil) }); n != 0 {
			t.Errorf("%v: %v allocations", argv, n)
		}
	}
}

// up --doctor is gone with the report it wrote at down: the refusal names the flag itself and says where the run's
// diagnosis is now (autopsy --run), before the core sees the call.
func TestUpDoctorIsRefusedWithAutopsy(t *testing.T) {
	for _, argv := range [][]string{{"up", "Notes", "--doctor"}, {"up", "--doctor", "--name", "a"}} {
		got := Rename(argv, newPaths("up", "autopsy"))
		if got == nil || got.Use != "" || got.Old != "up --doctor" ||
			!strings.HasPrefix(got.Message, "up --doctor was removed") || !strings.Contains(got.Message, "frostline autopsy --run RUN") {
			t.Errorf("%q: %+v", argv, got)
		}
	}
	// the other removed flags with no successor name the flag the same way
	for _, key := range []string{"doctor --bisect", "mcp --list-tools", "run --types"} {
		if got := Rename(strings.Fields(key), nil); got == nil || !strings.HasPrefix(got.Message, key+" was removed") {
			t.Errorf("%s: %+v", key, got)
		}
	}
}

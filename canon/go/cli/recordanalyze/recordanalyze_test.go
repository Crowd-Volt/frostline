package recordanalyze

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/render"
)

// call runs `record analyze WORDS --json` as the front does and decodes its one line.
func call(t *testing.T, words ...string) (code int, reply map[string]any, refused string) {
	t.Helper()
	var out bytes.Buffer
	refuse := func(kind render.ClientErrorKind, message string, _ nextstep.Step, c int) int {
		refused = string(kind) + ": " + message
		return c
	}
	code, handled := Route(append([]string{"record", "analyze"}, words...), &out, true, refuse, func(err error) int {
		refused = "internal: " + err.Error()
		return 1
	})
	if !handled {
		t.Fatalf("record analyze %v was not handled", words)
	}
	if refused == "" && json.Unmarshal(out.Bytes(), &reply) != nil {
		t.Fatalf("not one JSON line: %q", out.String())
	}
	return code, reply, refused
}

func fixtureDir(t *testing.T) string {
	t.Helper()
	abs, err := filepath.Abs(filepath.Join("testdata", "motion"))
	if err != nil {
		t.Fatal(err)
	}
	return abs
}

// A take folder (record --layers) keeps its export in motion/: the take, the folder and the file are the same export.
func TestTheTakeTheFolderAndTheFileAreOneExport(t *testing.T) {
	take := t.TempDir()
	if err := os.Symlink(fixtureDir(t), filepath.Join(take, "motion")); err != nil {
		t.Fatal(err)
	}
	var lists []string
	for _, path := range []string{take, fixtureDir(t), filepath.Join(fixtureDir(t), "motion.jsonl")} {
		code, reply, refused := call(t, path)
		if code != 0 || refused != "" || reply["ok"] != true {
			t.Fatalf("%s: exit %d %s %v", path, code, refused, reply)
		}
		moved, err := json.Marshal(reply["moved"])
		if err != nil {
			t.Fatal(err)
		}
		lists = append(lists, string(moved))
	}
	if len(lists) != 3 || lists[0] != lists[1] || lists[0] != lists[2] {
		t.Errorf("the three spellings list different moves: %v", lists)
	}
}

// A take of a device whose pushes land at once says so in every analysis of it: its summary.json does.
func TestATakeOfInstantNavigationIsNamed(t *testing.T) {
	take := t.TempDir()
	if err := os.Symlink(fixtureDir(t), filepath.Join(take, "motion")); err != nil {
		t.Fatal(err)
	}
	for _, body := range []string{`{"kept":3}`, `{"kept":3,"navigation":"instant: x"}`} {
		if err := os.WriteFile(filepath.Join(take, "summary.json"), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		for _, words := range [][]string{{take}, {take, "--stutter"}, {take, "--element", "Box"}} {
			_, reply, refused := call(t, words...)
			if named := reply["navigation"] == "instant: x"; refused != "" || named != strings.Contains(body, "navigation") {
				t.Errorf("%s %v: %s %v", body, words, refused, reply["navigation"])
			}
		}
	}
}

// The listing is `motion stop`'s moved list (top N), with the next call named; --element answers the moves the oracle holds.
func TestListingThenElementAnswersLikeTheOracle(t *testing.T) {
	want := oracle(t)
	code, reply, _ := call(t, fixtureDir(t), "--top", "15")
	if code != 0 {
		t.Fatalf("exit %d", code)
	}
	list, _ := want["list"].(map[string]any)
	sameValues(t, "moved", list["moved"], reply["moved"], 1e-9)
	if next, _ := reply["next"].(string); !strings.HasPrefix(next, "frostline record analyze "+fixtureDir(t)+" --element ") {
		t.Errorf("next %q", next)
	}
	_, reply, _ = call(t, fixtureDir(t), "--element", "Fader")
	expected, _ := want["analyze_Fader"].(map[string]any)
	sameValues(t, "analyze_Fader", expected["moves"], reply["moves"], 1e-9)
	plot := filepath.Join(t.TempDir(), "curve.png")
	_, reply, _ = call(t, fixtureDir(t), "--element", "Box", "--plot", plot)
	if body, err := os.ReadFile(plot); err != nil || !bytes.HasPrefix(body, []byte("\x89PNG")) || reply["plot"] != plot { //nolint:gosec // the test's own file
		t.Errorf("plot: %v %v", err, reply["plot"])
	}
}

func TestStutterAndTimeline(t *testing.T) {
	want := oracle(t)
	_, reply, _ := call(t, fixtureDir(t), "--stutter")
	stutter, _ := want["stutter_all"].(map[string]any)
	hitches, _ := stutter["hitches"].([]any)
	if reply["hitch_count"] != float64(len(hitches)) {
		t.Errorf("hitch_count %v, want %d", reply["hitch_count"], len(hitches))
	}
	_, reply, _ = call(t, fixtureDir(t), "--element", "Box", "--timeline", "--every", "7", "--fields", "cx")
	rows, _ := reply["timeline"].([]any)
	if len(rows) == 0 {
		t.Fatalf("no rows: %v", reply)
	}
	for _, row := range rows {
		if fields, _ := row.(map[string]any); len(fields) != 2 || fields["cx"] == nil {
			t.Fatalf("--fields cx kept %v", row)
		}
	}
}

// Every refusal is a usage error (exit 2) that says what is wrong.
func TestEveryRefusalIsAUsageError(t *testing.T) {
	for words, want := range map[string]string{
		"":                                   "name the take",
		"X --bogus":                          "unknown option --bogus",
		"X --timeline":                       "--timeline needs --element",
		"X --plot p.png":                     "--plot is read only with --element",
		"X --element A --stutter --timeline": "--stutter and --timeline are separate answers",
		"X --every 0 --element A --timeline": "--every takes a whole number",
		"X --element A --top 3":              "--top is read only without --element",
		"X Y":                                "one PATH only",
	} {
		args := strings.Fields(words)
		code, _, refused := call(t, args...)
		if code != 2 || !strings.HasPrefix(refused, "usage: ") || !strings.Contains(refused, want) {
			t.Errorf("%q: exit %d %q, want %q", words, code, refused, want)
		}
	}
	code, _, refused := call(t, filepath.Join(t.TempDir(), "none"))
	if code != 2 || !strings.Contains(refused, "no motion export in") {
		t.Errorf("missing take: exit %d %q", code, refused)
	}
	code, _, refused = call(t, fixtureDir(t), "--element", "Nothing")
	if code != 2 || !strings.Contains(refused, "no element labelled 'Nothing'") {
		t.Errorf("unknown element: exit %d %q", code, refused)
	}
}

func TestHelpRecordAnalyzeIsTheHelp(t *testing.T) {
	var out bytes.Buffer
	if code, handled := Route([]string{"help", "record", "analyze"}, &out, false, nil, nil); !handled || code != 0 || out.String() != Help {
		t.Errorf("help record analyze: handled %v exit %d %q", handled, code, out.String())
	}
}

func TestOtherRecordWordsAreNotOurs(t *testing.T) {
	for _, tokens := range [][]string{{"record", "/tmp/take"}, {"record"}, {"motion", "analyze"}} {
		if _, handled := Route(tokens, &bytes.Buffer{}, true, nil, nil); handled {
			t.Errorf("%v was taken", tokens)
		}
	}
}

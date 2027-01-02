package flowplan

import (
	"embed"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"
)

// flows are the review flows and the spellings of launchApp the tests read (the domain opens no files).
//
//go:embed testdata/*.yaml testdata/launch.json
var flows embed.FS

func read(t *testing.T, name string) *Plan {
	t.Helper()
	text, err := flows.ReadFile("testdata/" + name)
	if err != nil {
		t.Fatal(err)
	}
	p, err := Read(string(text))
	if err != nil {
		t.Fatalf("%s: %v", name, err)
	}
	return p
}

// The states and step numbers of the Ignite review flow are the ones `frostline test flow` reported for it (review-flows,
// MEASURED on the 4 Ignite runs): login 3, login-error 8, welcome 15, podcasts 19.
func TestIgniteStatesAreNumberedAsTheEngineNumbersThem(t *testing.T) {
	p := read(t, "ignite.yaml")
	if len(p.Steps) != 19 {
		t.Fatalf("steps %d, want 19", len(p.Steps))
	}
	want := []State{
		{ID: "login", Step: 3, Labels: []string{"Tap to log in!"}},
		{ID: "login-error", Step: 8, Labels: []string{"can't be blank"}},
		{ID: "welcome", Step: 15},
		{ID: "podcasts", Step: 19, Labels: []string{"RNR .*"}},
	}
	if got := p.States(); !reflect.DeepEqual(got, want) {
		t.Fatalf("states\n got %+v\nwant %+v", got, want)
	}
}

func TestParityLabStatesCarryTheirAssertions(t *testing.T) {
	p := read(t, "paritylab.yaml")
	got := p.States()
	if len(got) != 6 || got[2].ID != "open-sheet" || got[2].Step != 10 || !reflect.DeepEqual(got[2].Labels, []string{"Order #1,042"}) {
		t.Fatalf("states %+v", got)
	}
}

func TestFindTakesAStateOrAStepNumber(t *testing.T) {
	p := read(t, "paritylab.yaml")
	if s, err := p.Find("success"); err != nil || s.Step != 7 {
		t.Fatalf("success: %+v %v", s, err)
	}
	if s, err := p.Find("6"); err != nil || s.Step != 6 || !reflect.DeepEqual(s.Labels, []string{"Trail running shoes"}) {
		t.Fatalf("6: %+v %v", s, err)
	}
	for _, bad := range []string{"0", "99", "nope", "-1"} {
		if _, err := p.Find(bad); !errors.Is(err, ErrNoState) {
			t.Fatalf("%s: %v", bad, err)
		}
	}
}

func TestCutKeepsTheHeaderAndTheFirstNSteps(t *testing.T) {
	p := read(t, "ignite.yaml")
	cut, dropped := p.Cut(8, false)
	if dropped {
		t.Fatal("dropped a launch it was not asked to")
	}
	q, err := Read(cut)
	if err != nil {
		t.Fatal(err)
	}
	if len(q.Steps) != 8 || q.Steps[7].Shot != "login-error" || !strings.HasPrefix(cut, "# Review states") || !strings.Contains(cut, "appId: com.helloworld\n") {
		t.Fatalf("cut:\n%s", cut)
	}
	whole, _ := p.Cut(len(p.Steps), false)
	if r, err := Read(whole); err != nil || r == nil || len(r.Steps) != 19 {
		t.Fatalf("the whole flow lost steps: %v %+v", err, r)
	}
}

func TestCutDropsOnlyAPlainLeadingLaunch(t *testing.T) {
	plain := read(t, "paritylab.yaml")
	cut, dropped := plain.Cut(4, true)
	q, err := Read(cut)
	if err != nil || !dropped || len(q.Steps) != 3 || q.Steps[0].Cmd != "openLink" {
		t.Fatalf("dropped %v err %v cut:\n%s", dropped, err, cut)
	}
	cleared := read(t, "ignite.yaml") // launchApp with clearState: never dropped
	cut, dropped = cleared.Cut(3, true)
	if q, err := Read(cut); err != nil || q == nil || dropped || len(q.Steps) != 3 {
		t.Fatalf("dropped a launch with options:\n%s", cut)
	}
}

func TestAppIDIsTheHeaders(t *testing.T) {
	for text, want := range map[string]string{
		"appId: com.example.app\n---\n- launchApp\n":                 "com.example.app",
		"# a note\nappId: \"com.example.app\" \r\n---\r\n- back\r\n": "com.example.app",
		"appId: ${APP_ID}\n---\n- launchApp\n":                       "",
		"---\nappId: not.the.header\n":                               "",
		"name: x\n---\n- [flow, style]\n":                            "",
	} {
		if got := AppID(text); got != want {
			t.Errorf("%q: %q", text, got)
		}
	}
}

// The plan says "anew" only where the flow engine starts the app anew, however the step is written: else a device would be given another build
// under a flow that wanted to go on with the running app. Where it is not sure it says no, and the answer names the build that is kept.
// tests/test_flow_launch_spellings.py asks the engine about the same rows.
func TestAFlowStartsTheAppAnewWhereTheEngineDoes(t *testing.T) {
	raw, err := flows.ReadFile("testdata/launch.json")
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Step         string
		Engine, Plan bool
	}
	if err = json.Unmarshal(raw, &rows); err != nil || len(rows) < 30 {
		t.Fatalf("%d rows, %v", len(rows), err)
	}
	for _, row := range rows {
		if row.Plan && !row.Engine {
			t.Errorf("%q: the row lets the plan say anew where the engine keeps the app", row.Step)
		}
		p, readErr := Read("appId: dev.test.mine\n---\n" + row.Step + "\n- tapOn: A\n")
		if readErr != nil {
			t.Fatalf("%q: %v", row.Step, readErr)
		}
		if got := p.StartsAnew("dev.test.mine"); got != row.Plan {
			t.Errorf("%q: %v", row.Step, got)
		}
	}
}

func TestAFlowStartsTheAppAnew(t *testing.T) {
	for commands, want := range map[string]bool{
		"- launchApp\n":                                    true,
		"- launchApp:\n    clearState: true\n":             true,
		"- launchApp: dev.test.mine\n":                     true,
		"- launchApp:\n    appId: \"dev.test.mine\"\n":     true,
		"- launchApp: com.apple.Preferences\n":             false,
		"- launchApp:\n    appId: com.apple.Preferences\n": false,
		"- launchApp:\n    stopApp: false\n":               false,
		"- waitForAnimationToEnd\n- launchApp\n":           false,
	} {
		p, err := Read("appId: dev.test.mine\n---\n" + commands)
		if err != nil {
			t.Fatal(err)
		}
		if got := p.StartsAnew("dev.test.mine"); got != want {
			t.Errorf("%q: %v", commands, got)
		}
	}
}

func TestOtherShapesAreRefused(t *testing.T) {
	for name, text := range map[string]string{
		"flow style":    "appId: x\n---\n[launchApp, {tapOn: A}]\n",
		"inline map":    "appId: x\n---\n- {tapOn: A}\n",
		"no list":       "appId: x\n---\ntapOn: A\n",
		"dedent":        "appId: x\n---\n  - launchApp\n- tapOn: A\n",
		"empty":         "appId: x\n---\n",
		"not an item":   "appId: x\n---\n- launchApp\nfoo: bar\n",
		"bare dash end": "appId: x\n---\n-launchApp\n",
	} {
		if _, err := Read(text); !errors.Is(err, ErrShape) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestScalarsAndDuplicateStates(t *testing.T) {
	text := "appId: x\n---\n- launchApp\n- assertVisible: 'it''s here' # why\n- takeScreenshot: \"Home Page\"\n- tapOn: A\n" +
		"- assertVisible:\n    text: Second\n- takeScreenshot:\n    path: shots/Home Page\n- extendedWaitUntil:\n    visible: Maybe\n" +
		"    optional: true\n- takeScreenshot: end\n"
	p, err := Read(text)
	if err != nil {
		t.Fatal(err)
	}
	want := []State{{ID: "home-page", Step: 3, Labels: []string{"it's here"}}, {ID: "home-page-6", Step: 6, Labels: []string{"Second"}},
		{ID: "end", Step: 8, Labels: []string{"Second"}}}
	if got := p.States(); !reflect.DeepEqual(got, want) {
		t.Fatalf("\n got %+v\nwant %+v", got, want)
	}
}

func FuzzRead(f *testing.F) {
	for _, name := range []string{"ignite.yaml", "paritylab.yaml"} {
		text, err := flows.ReadFile("testdata/" + name)
		if err != nil {
			f.Fatal(err)
		}
		f.Add(string(text), 3)
	}
	f.Fuzz(func(t *testing.T, text string, n int) {
		p, err := Read(text)
		if err != nil {
			return
		}
		_ = p.States()
		if n < 0 || n > len(p.Steps) {
			return
		}
		cut, _ := p.Cut(n, n%2 == 0)
		if n > 0 {
			if q, err := Read(cut); err == nil && len(q.Steps) > n {
				t.Fatalf("cut to %d has %d steps", n, len(q.Steps))
			}
		}
	})
}

// A double-quoted text reads its YAML escapes, a single-quoted one its doubled quotes: the labels are the texts Maestro matches.
func TestQuotedTextsReadTheirEscapes(t *testing.T) {
	p, err := Read("appId: x\n---\n- launchApp\n" +
		`- assertVisible: "say \"hi\"\\ there # not a comment"` + "\n" +
		`- assertVisible: "café\/menu"` + "\n" +
		`- assertVisible: 'it''s \d+'` + "\n" +
		"- takeScreenshot: end\n")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{`say "hi"\ there # not a comment`, "café/menu", `it's \d+`}
	states := p.States()
	if len(states) != 1 || !reflect.DeepEqual(states[0].Labels, want) {
		t.Fatalf("states %+v, want labels %q", states, want)
	}
}

// The flow review/serve.py writes for a run (replay_flow): each checkpoint is a state, with the anchor labels it asserts there.
func TestAReviewFlowsCheckpointsAreItsStates(t *testing.T) {
	p := read(t, "review.yaml")
	want := []State{
		{ID: "start", Step: 3, Labels: []string{`Choose a fixture to load\.`}},
		{ID: "open-sheet", Step: 8, Labels: []string{`It's \$5\.00 \(a\+b\)`, "Sheet"}},
	}
	if got := p.States(); !reflect.DeepEqual(got, want) {
		t.Fatalf("\n got %+v\nwant %+v", got, want)
	}
	cut, dropped := p.Cut(8, true)
	if q, err := Read(cut); err != nil || q == nil || !dropped || len(q.Steps) != 7 || q.Steps[2].Cmd != "tapOn" {
		t.Fatalf("cut (%v):\n%s", err, cut)
	}
}

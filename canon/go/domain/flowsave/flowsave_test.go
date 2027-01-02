package flowsave

import (
	_ "embed"
	"fmt"
	"strings"
	"testing"
)

//go:embed testdata/record.jsonl
var record []byte

//go:embed testdata/saved.yaml
var saved string

// testdata/record.jsonl is a run as the service kept it: one app, used by hand from the shell, with calls that failed in between.
// canon/stack/tools/tests/test_flow_saved.py hands the flow made of it to the reader of `test flow`.
func TestARunBecomesAFlow(t *testing.T) {
	if got := Write("dev.example.ask", record, false); string(got.YAML) != saved {
		t.Errorf("the flow is now\n%s", got.YAML)
	}
}

// A launchApp without permissions allows everything: a question that was answered by hand would not come when the flow is played.
func TestAQuestionThatWasAnsweredIsAskedAgain(t *testing.T) {
	cleared := `{"argv":["relaunch","--clear-state"],"result":{"ok":true}}`
	shown := `{"argv":["look"],"result":{"ok":true,"labels":[` + row("OK", "", 210, 500, 130, 40) + `],"system_alert":{"title":"?","buttons":["OK"]}}}`
	for name, tc := range map[string]struct {
		want  string
		lines []string
	}{
		"a word of iOS":      {lines: []string{started, tapped("Allow", 275, 520)}, want: "- launchApp:\n    permissions: {all: unset}\n- tapOn: \"Allow\"\n"},
		"a button it showed": {lines: []string{started, shown, tapped("OK", 275, 520)}, want: "- launchApp:\n    permissions: {all: unset}\n- tapOn: \"OK\"\n"},
		"with cleared data":  {lines: []string{cleared, tapped("Allow", 275, 520)}, want: "- launchApp:\n    clearState: true\n    permissions: {all: unset}\n- tapOn: \"Allow\"\n"},
		"no question":        {lines: []string{started, tapped("OK", 275, 520)}, want: "- launchApp\n- tapOn: \"OK\"\n"},
	} {
		got := Write("dev.example.app", []byte(strings.Join(tc.lines, "\n")+"\n"), false)
		if !strings.Contains(string(got.YAML), "---\n"+tc.want) {
			t.Errorf("%s:\n%s", name, got.YAML)
		}
	}
}

func look(rows ...string) string {
	return `{"argv":["look"],"result":{"ok":true,"labels":[` + strings.Join(rows, ",") + `]}}`
}

func row(label, id string, x, y, w, h float64) string {
	return fmt.Sprintf(`{"label":%q,"id":%q,"frame":[%g,%g,%g,%g],"x":%g,"y":%g,"button":true}`, label, id, x, y, w, h, x+w/2, y+h/2)
}

func tapped(label string, x, y float64) string {
	return fmt.Sprintf(`{"argv":["tap",%q],"result":{"ok":true,"label":%q,"tap":[%g,%g]}}`, label, label, x, y)
}

const started = `{"argv":["up","app"],"result":{"ok":true}}`

// steps are the lines of the flow after its first step.
func steps(t *testing.T, lines ...string) (string, *Flow) {
	t.Helper()
	got := Write("dev.example.app", []byte(started+"\n"+strings.Join(lines, "\n")+"\n"), false)
	_, body, ok := strings.Cut(string(got.YAML), "---\n- launchApp\n")
	if !ok {
		t.Fatalf("no first step in\n%s", got.YAML)
	}
	return body, got
}

func TestAThingIsNamedByWhatHoldsLongest(t *testing.T) {
	for name, c := range map[string]struct {
		want  string
		lines []string
	}{
		"its identifier": {"- tapOn:\n    id: \"pay\"\n", []string{look(row("Pay now", "pay", 10, 100, 80, 20)), tapped("Pay now", 50, 110)}},
		"its words, when two have the identifier": {"- tapOn: \"Pay\"\n", []string{
			look(row("Pay", "cell", 10, 100, 80, 20), row("Ship", "cell", 10, 140, 80, 20)), tapped("Pay", 50, 110)}},
		"its words and which of them": {"- tapOn:\n    text: \"Add\"\n    index: 2\n", []string{
			look(row("Add", "", 200, 300, 40, 20), row("Add", "", 10, 100, 40, 20), row("Add", "", 200, 100, 40, 20)), tapped("Add", 220, 310)}},
		"a button and the text in it are one": {"- tapOn: \"Add\"\n", []string{
			look(row("Add", "", 10, 100, 80, 40), row("Add", "", 30, 110, 40, 20)), tapped("Add", 50, 120)}},
		"its words as they are, not as a pattern": {`- tapOn: "\\$5\\.00 \\(a\\+b\\)\\?"` + "\n", []string{tapped("$5.00 (a+b)?", 50, 110)}},
		"what moved since the look":               {"- tapOn:\n    id: \"pay\"\n", []string{look(row("Pay", "pay", 10, 100, 80, 20)), tapped("Pay", 50, 400)}},
		"which one the call said":                 {"- tapOn:\n    text: \"Add\"\n    index: 1\n", []string{`{"argv":["tap","Add","--index=1"],"result":{"ok":true,"label":"Add","tap":[1,2]}}`}},
		"a place, when nothing there has a name":  {"- tapOn:\n    point: \"300,500\"\n", []string{`{"argv":["tap","300","500"],"result":{"ok":true,"x":300,"y":500}}`}},
		"what a place hit": {"- tapOn: \"Save\"\n", []string{look(row("Save", "", 10, 100, 80, 20), row("Form", "", 0, 0, 400, 800)),
			`{"argv":["tap","20","110"],"result":{"ok":true,"x":20,"y":110}}`}},
		"a ref of the last look": {"- tapOn: \"Second\"\n", []string{
			`{"argv":["look","--only=buttons"],"result":{"ok":true,"rows":[{"ref":"@e1~s4","label":"First","c":[50,100]},{"ref":"@e2~s4","label":"Second","c":[50,140]}]}}`,
			`{"argv":["tap","@e2"],"result":{"ok":true,"tap":[50,140]}}`}},
		"no name that we gave it": {"- tapOn:\n    point: \"50,110\"\n", []string{look(row("<secure field>", "", 10, 100, 80, 20)),
			`{"argv":["tap","50","110"],"result":{"ok":true,"x":50,"y":110}}`}},
	} {
		if got, _ := steps(t, c.lines...); !strings.HasPrefix(got, c.want) {
			t.Errorf("%s: got\n%swant\n%s", name, got, c.want)
		}
	}
}

func TestWhatWasTypedAsASecretStaysOut(t *testing.T) {
	got, flow := steps(t, `{"argv":["type","--secret","--into=Password"],"result":{"ok":true,"text":"<secret: 6 chars>"}}`,
		`{"argv":["type","hunter2"],"result":{"ok":true,"text":"hunter2","field_secure":true}}`,
		`{"argv":["type","Ada ${HOME}"],"result":{"ok":true,"text":"Ada ${HOME}","field_secure":"unknown"}}`,
		`{"argv":["device","open-url"],"result":{"ok":true}}`)
	want := "- tapOn: \"Password\"\n- inputText: \"${PASSWORD}\"\n- inputText: \"${PASSWORD_2}\"\n- inputText: \"Ada ${'$'}{HOME}\"\n- openLink: \"${LINK}\"\n"
	if !strings.HasPrefix(got, want) {
		t.Errorf("got\n%swant\n%s", got, want)
	}
	if strings.Contains(string(flow.YAML), "hunter2") || strings.Join(flow.Needs, " ") != "PASSWORD PASSWORD_2 LINK" {
		t.Errorf("needs %v in\n%s", flow.Needs, flow.YAML)
	}
}

func TestOnlyWhatWorkedSinceTheLastStartIsInIt(t *testing.T) {
	record := started + "\n" + tapped("Old", 1, 1) + "\n" + `{"argv":["relaunch","--clear-state"],"result":{"ok":true}}` + "\n" +
		`{"argv":["tap","Gone"],"result":{"ok":false,"error":"not-found"}}` + "\nnot json\n" + tapped("New", 1, 1) + "\n"
	got := Write("dev.example.app", []byte(record), false)
	if want := "---\n- launchApp:\n    clearState: true\n- tapOn: \"New\"\n"; !strings.HasSuffix(string(got.YAML), want) || got.Steps != 2 {
		t.Errorf("%d steps in\n%s", got.Steps, got.YAML)
	}
	if notes := strings.Join(got.Notes, "; "); !strings.Contains(notes, "1 lines of the record") || !strings.Contains(notes, "checks nothing yet") {
		t.Errorf("notes: %s", notes)
	}
	if got = Write("dev.example.app", []byte(record), true); !strings.Contains(string(got.YAML), "---\n- launchApp\n- tapOn: \"Old\"\n- launchApp:\n") {
		t.Errorf("the whole run is\n%s", got.YAML)
	}
}

func TestEveryOtherCallHasItsStep(t *testing.T) {
	for argv, want := range map[string]string{
		`"tap","Feed","--frames=8","--out=f.png"`:       "- tapOn: \"Feed\"\n",
		`"swipe","--toward=up"`:                         "- swipe:\n    direction: UP\n",
		`"key","back"`:                                  "- back\n",
		`"key","return"`:                                "- pressKey: Enter\n",
		`"key","backspace","--count=3"`:                 "- eraseText: 3\n",
		`"key","dismiss"`:                               "- hideKeyboard\n",
		`"key","--down","up"`:                           "# keys were held here",
		`"wait","Done"`:                                 "- extendedWaitUntil:\n    visible: \"Done\"\n    timeout: 10000\n",
		`"wait","Busy","--gone"`:                        "- extendedWaitUntil:\n    notVisible: \"Busy\"\n",
		`"wait","--still"`:                              "- waitForAnimationToEnd\n",
		`"expect","--visible=3 items","--gone=Empty"`:   "- assertVisible: \"3 items\"\n- assertNotVisible: \"Empty\"\n",
		`"expect","--visible=a.b","--contains"`:         `- assertVisible: ".*a\\.b.*"` + "\n",
		`"device","rotate","landscape-left"`:            "- setOrientation: LANDSCAPE_LEFT\n",
		`"device","appearance","dark"`:                  "- setDarkMode: enabled\n",
		`"device","home"`:                               "- pressKey: Home\n",
		`"device","foreground"`:                         "- launchApp:\n    stopApp: false\n",
		`"device","location","set","--","-33.92,18.42"`: "- setLocation:\n    latitude: -33.92\n    longitude: 18.42\n",
		`"device","location","set","--","NaN,18"`:       "",
		`"device","shake"`:                              "# here: frostline device shake\n",
		`"gesture","pinch","1","2","3"`:                 "# a pinch was made here",
		`"tap","Volume","--set=80%"`:                    "# here: Volume was set to 80%; a flow has no step",
		`"tap","--text=8","--set=9","--set=PM\n- back"`: "# here: 8 was set to 9, PM - back; a flow has no step",
	} {
		if got, _ := steps(t, `{"argv":[`+argv+`],"result":{"ok":true}}`); !strings.HasPrefix(got, want) || want == "" && strings.HasPrefix(got, "- ") {
			t.Errorf("%s: got\n%swant\n%s", argv, got, want)
		}
	}
	got, _ := steps(t, `{"argv":["swipe","10","700","10","200"],"result":{"ok":true,"from":[10,700],"to":[10,200],"duration_ms":300}}`,
		`{"argv":["tap","Row","--hold-ms=900","--expect-visible=Delete?"],"result":{"ok":true,"label":"Row","tap":[1,2]}}`)
	if want := "- swipe:\n    start: \"10,700\"\n    end: \"10,200\"\n    duration: 300\n- longPressOn: \"Row\"\n- extendedWaitUntil:\n    visible: \"Delete\\\\?\"\n    timeout: 10000\n"; got != want {
		t.Errorf("got\n%swant\n%s", got, want)
	}
}

// What the screen said is the app's: no label leaves its own line, and a screen without end keeps nobody busy.
func TestAHostileLabelStaysAText(t *testing.T) {
	bad := "x\"\n- runFlow: /etc/passwd #\u2028\u0085\x7f\\"
	got, _ := steps(t, look(row("A", "", 0, 100, 10, 10)), fmt.Sprintf(`{"argv":["tap",%q],"result":{"ok":true,"label":%q,"tap":[1,2]}}`, bad, bad),
		look(row(bad, "", 0, 100, 10, 10)), fmt.Sprintf(`{"argv":["device",%q],"result":{"ok":true}}`, bad))
	for line := range strings.Lines(got) {
		if strings.HasPrefix(line, "- runFlow") || strings.ContainsAny(line, "\u2028\u0085\x7f") {
			t.Errorf("a line of its own: %q", line)
		}
	}
	rows := make([]string, 20_000)
	for i := range rows {
		rows[i] = row("Same", "", 10, float64(i), 80, 1000)
	}
	lines := []string{look(rows...)}
	for i := range 1000 {
		lines = append(lines, tapped("Same", 20, float64(i)+500))
	}
	if _, flow := steps(t, lines...); flow.Steps != stepsMost {
		t.Errorf("%d steps", flow.Steps)
	}
}

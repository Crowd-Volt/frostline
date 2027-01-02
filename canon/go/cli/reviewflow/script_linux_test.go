//go:build linux

package reviewflow

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/review"
)

// openers is what Frostline's TypeScript reader counts: a script may hold 512 (goru-worker maxTSDelimiters).
func openers(text string) int {
	n := 0
	for _, c := range text {
		if strings.ContainsRune("([{<", c) {
			n++
		}
	}
	return n
}

// The steps share a TypeScript script with the wrapper, whose own brackets count too.
func TestTheWrapperLeavesRoomForTheSteps(t *testing.T) {
	points := make([]point, 60)
	for i := range points {
		points[i] = &[2]float64{12.5, 700}
	}
	text, mark, line := script(&Steps{Body: "STEPS", Typed: true}, [2]float64{402, 874}, plan{points: points, until: 7, short: true})
	if n := openers(text); n > 230 {
		t.Errorf("%d brackets are the wrapper's own", n)
	}
	if strings.Contains(text, "{{") || strings.Contains(text, "@ts-nocheck") || !strings.Contains(text, mark) || !strings.Contains(text, "const __until = 7,") {
		t.Errorf("a hole in it, or no check:\n%s", text)
	}
	if lines := strings.Split(text, "\n"); lines[line-1] != "STEPS" {
		t.Errorf("the steps begin on line %d", line)
	}
	text, _, line = script(&Steps{Body: "STEPS", Flow: true}, [2]float64{402, 874}, plan{})
	if lines := strings.Split(text, "\n"); lines[line-1] != "STEPS" || !strings.HasPrefix(text, "// @ts-nocheck\n") || strings.Contains(text, "{{") || !strings.Contains(text, "const __press") {
		t.Errorf("a flow's script:\n%s", text)
	}
}

// An app that names everything that runs, again after every input, must not push the play's own answer out of what a run may print.
func TestWhatRanNeverCrowdsOutTheAnswer(t *testing.T) {
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("node runs the wrapper here")
	}
	text, mark, _ := script(&Steps{Body: "(d) => { for (let i = 0; i < 30; i++) d.tap('Cart') }"}, [2]float64{402, 874}, plan{})
	play := func(names int) (out told, size int) {
		t.Helper()
		phone := fmt.Sprintf(`const fl = new Proxy(function () {}, { get: (_t, k) => k === "logs" ? () => ({ lines: [{ message: "frostline-ran: " + Array.from({ length: %d }, (_, i) => "p" + i).join(" ") }] }) :
  k === "record" ? (o) => o.during() : k === "then" ? undefined : k === Symbol.iterator ? [][Symbol.iterator] : k === "frame" ? [0, 0, 40, 40] : k === "x" || k === "y" ? 9 : fl, apply: () => fl });
globalThis.d = fl;
`, names)
		file := filepath.Join(t.TempDir(), "play.mjs")
		if err := os.WriteFile(file, []byte(phone+text), 0o600); err != nil {
			t.Fatal(err)
		}
		said, err := exec.CommandContext(t.Context(), node, file).CombinedOutput() // #nosec G204 -- this test's own file
		_, line, found := strings.Cut(string(said), mark)
		if err != nil || !found || json.Unmarshal([]byte(line), &out) != nil {
			t.Fatalf("%v %.2000s", err, said)
		}
		return out, len(line)
	}
	few, _ := play(3)
	if got := few.ran(&logged{}, time.Time{}); len(got) != 31 || strings.Join(got[0], " ") != "p0 p1 p2" || len(few.Began) != 30 {
		t.Errorf("each name once, where it was heard first: %v", got)
	}
	many, size := play(9000)
	var got []string
	for _, names := range many.ran(&logged{}, time.Time{}) {
		got = append(got, names...)
	}
	if size > answerBytes || len(got) < 1500 || !slices.Contains(got, "...") {
		t.Errorf("%d bytes, %d names", size, len(got))
	}
}

// Nobody can guess the bare phone's name, so steps cannot make an input that is not recorded.
func TestTheBarePhoneHasASecretName(t *testing.T) {
	one, _, _ := script(&Steps{Body: "(d) => __phone.tap(1, 1)"}, [2]float64{402, 874}, plan{})
	two, _, _ := script(&Steps{Body: "(d) => 1"}, [2]float64{402, 874}, plan{})
	name := func(text string) string { _, rest, _ := strings.Cut(text, "const __phone"); return rest[:13] }
	if name(one) == name(two) || !strings.Contains(one, "__phone.tap(1, 1)") {
		t.Errorf("%s %s", name(one), name(two))
	}
}

func TestOneInputIsSteppedAgainAndNotAll(t *testing.T) {
	p := func(x float64) point { return &[2]float64{x, 1} }
	first := &played{Played: &review.Played{Inputs: []review.Input{{Verb: "tap"}, {Verb: "type"}, {Verb: "tap"}, {Verb: "swipe"}, {Verb: "tap"}}}, points: []point{p(1), p(2), p(3)}}
	how := planFor(first, "2")
	if !how.short || how.until != 2 || !slices.EqualFunc(how.points, []point{nil, first.points[1], nil}, func(a, b point) bool { return a == b }) {
		t.Errorf("%+v", how)
	}
	if got := stepsAt(how.points, first.Inputs); !slices.Equal(got, []bool{false, false, true, false, false}) {
		t.Errorf("%v", got)
	}
	if got := placesOf(how.points); got != ";2,1;" {
		t.Errorf("%q", got)
	}
}

func TestTheWordsOfTheCommand(t *testing.T) {
	flow := file(t, "buy.ts", "d.tap(\"Pay\");")
	r, o, err := parse([]string{"Old", "./new/Shop.app", "--flow", flow, "--meant", "Pay", "--meant", "Total", "--dark", "--large-text", "--no-motion", "--wait", "20", "--out", "answer"}, "/home/ana")
	if err != nil {
		t.Fatal(err)
	}
	if r.Before != "Old" || r.After != "/home/ana/new/Shop.app" || !slices.Equal(r.Meant, []string{"Pay", "Total"}) || !slices.Equal(r.Rounds, []string{review.Dark, review.LargeText}) ||
		!r.Still || o.out != "answer" || o.wait.Seconds() != 20 || r.File != "buy.ts" {
		t.Errorf("%+v %+v", r, o)
	}
	for _, words := range [][]string{{"Old"}, {"Old", "New"}, {"Old", "New", "More", "--flow", flow}, {"Old", "New", "--flow", flow, "--approve"}, {"Old", "New", "--flow", flow, "--wait", "0"},
		{"Old", "New", "--flow", flow, "--times", "90"}, {"Old", "New", "--flow", "/no/such.yaml"}, {"Old", "New", "--flow", flow, "--meant", " "}} {
		if _, _, err := parse(words, "/"); err == nil {
			t.Errorf("%q is taken", words)
		}
	}
}

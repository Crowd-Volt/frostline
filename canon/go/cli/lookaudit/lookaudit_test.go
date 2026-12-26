package lookaudit_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/cli/frontargs"
	"frostline/cli/lookaudit"
	"frostline/cli/lookdiff"
	"frostline/domain/nextstep"
	"frostline/schema"
)

const (
	wide = 402
	high = 874
)

type rgb = [3]byte

var (
	white = rgb{255, 255, 255}
	black = rgb{0, 0, 0}
	grey  = rgb{170, 170, 170} // 2.32:1 on white
)

// view is one node of a tree under test: its JSON fields beside those every node has.
type view map[string]any

// app is a screen: its nodes, and what is drawn on white.
type app struct {
	// leftOut is the count by which the tree says that it left out a part, if it did.
	leftOut string
	picture *lookdiff.Image
	nodes   []view
	// looking runs before each look, with the number of looks before it: a screen that moves changes here.
	looking func(look int)
	// covered are the nodes under a sheet: the default look counts them and lists the others.
	covered []int
	// labelsCut says that the default look left out a part.
	labelsCut bool
}

func (a *app) labels() map[string]any {
	rows := []map[string]any{}
	for i, n := range a.nodes {
		if name, _ := n["label"].(string); name != "" && !slices.Contains(a.covered, i) {
			frame, _ := n["f"].([4]float64)
			rows = append(rows, map[string]any{"label": name, "role": "text", "frame": frame, "x": frame[0], "y": frame[1]})
		}
	}
	return map[string]any{"ok": true, "labels": rows, "nodes_hidden": map[string]int{"covered": len(a.covered)}}
}

func newApp() *app {
	a := &app{picture: &lookdiff.Image{W: wide, H: high, Pix: bytes.Repeat([]byte{255}, wide*high*4)}}
	a.add(-1, "UIWindow", [4]float64{0, 0, wide, high}, nil)
	return a
}

// add puts a node under parent and returns its index.
func (a *app) add(parent int, class string, frame [4]float64, more view) int {
	n := view{"i": len(a.nodes), "p": parent, "cls": class, "f": frame, "vis": true}
	for key, value := range more {
		n[key] = value
	}
	a.nodes = append(a.nodes, n)
	return len(a.nodes) - 1
}

func (a *app) fill(x, y, w, h int, c rgb) {
	for py := y; py < y+h; py++ {
		for px := x; px < x+w; px++ {
			copy(a.picture.Pix[(py*wide+px)*4:], c[:])
		}
	}
}

// write draws a line of letters at y: bars in colour c, a third of the width.
func (a *app) write(y, h int, c rgb) {
	for x := 24; x < 144; x += 6 {
		a.fill(x, y, 2, h, c)
	}
}

type outcome struct {
	stdout, stderr string
	asked          []map[string]any
	reply          struct {
		Error   string
		Message string
		Next    string
		Note    string
		Cmd     string
		Audit   struct {
			Unchecked  string
			Findings   []lookaudit.Finding
			Unmeasured []lookaudit.Unmeasured
			Controls   int
			Texts      int
			Measured   int `json:"texts_measured"`
			Errors     int
			Warnings   int
			Infos      int
		}
		Exit int
		OK   bool
	}
	code int
}

// run parses argv with the shipped grammar and audits the app.
func run(t *testing.T, a *app, truncated string, jsonMode bool, argv ...string) *outcome {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := argparse.Parse(&catalog, append([]string{"look"}, argv...), argparse.Options{JSON: jsonMode})
	if err != nil {
		t.Fatal(err)
	}
	command := frontargs.For(&catalog, parsed)
	if command == nil {
		t.Fatalf("%q is not the frostline command's own", argv)
	}
	var stdout, stderr bytes.Buffer
	got := &outcome{}
	got.code = command(t.Context(), parsed.Args, &frontargs.Front{
		JSON: jsonMode, Stdout: &stdout, Stderr: &stderr, Home: t.TempDir(), Device: "d1",
		Look: func(_ context.Context, args schema.RawArgs, out, _ io.Writer) int {
			plain := map[string]any{}
			data, _ := json.Marshal(args)
			_ = json.Unmarshal(data, &plain)
			if a.looking != nil {
				a.looking(len(got.asked))
			}
			got.asked = append(got.asked, plain)
			switch {
			case plain["raw"] == true:
				tree := map[string]any{"ok": true, "screen": [2]int{wide, high}, "nodes": a.nodes, "truncated": json.RawMessage(truncated)}
				if a.leftOut != "" {
					tree[a.leftOut] = 1
					if a.leftOut == "truncated_note" {
						tree[a.leftOut] = "Part of the app answered too slowly and is missing here."
					}
				}
				_ = json.NewEncoder(out).Encode(tree)
			case plain["all_labels"] == true:
				seen := a.labels()
				if a.labelsCut {
					seen["tree_truncated"] = true
				}
				_ = json.NewEncoder(out).Encode(seen)
			default:
				_, _ = out.Write(lookdiff.EncodePNG(a.picture.W, a.picture.H, a.picture.Pix))
			}
			return 0
		},
		Refuse: func(kind, message string, next nextstep.Said, code int) int {
			line, _ := json.Marshal(map[string]any{"ok": false, "cmd": "look", "error": kind, "message": message, "next": next.Next, "hint": next.Hint, "or": next.Or, "exit": code})
			stdout.Write(append(line, '\n'))
			return code
		},
	})
	got.stdout, got.stderr = stdout.String(), stderr.String()
	if jsonMode {
		if err := json.Unmarshal(stdout.Bytes(), &got.reply); err != nil {
			t.Fatalf("reply %q: %v (stderr %q)", got.stdout, err, got.stderr)
		}
	}
	return got
}

func audit(t *testing.T, a *app) *outcome {
	t.Helper()
	return run(t, a, "0", true, "--audit")
}

// want fails unless the audit found exactly these, each as "severity rule label".
func want(t *testing.T, a *app, expected ...string) *outcome {
	t.Helper()
	got := audit(t, a)
	found := make([]string, 0, len(expected))
	for i := range got.reply.Audit.Findings {
		f := &got.reply.Audit.Findings[i]
		found = append(found, strings.TrimSpace(fmt.Sprintf("%s %s %s", f.Severity, f.Rule, f.Label)))
	}
	slices.Sort(found)
	slices.Sort(expected)
	if !slices.Equal(found, expected) {
		t.Fatalf("found %q, want %q\n%s", found, expected, got.stdout)
	}
	return got
}

func TestAButtonWithNoNameIsAnError(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UIButton", [4]float64{20, 100, 44, 44}, view{"button": true})
	got := want(t, a, "error missing-label")
	if got.code != 1 || got.reply.OK || got.reply.Error != "expectation" || got.reply.Exit != 1 || got.reply.Next != "frostline --device d1 look --audit" || got.reply.Cmd != "look" {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	if f := got.reply.Audit.Findings[0]; f.Role != "button" || f.Frame != [4]float64{20, 100, 44, 44} || f.Fix == "" || !strings.Contains(f.Message, `VoiceOver says only "button"`) {
		t.Fatalf("%+v", f)
	}
}

// The observer names an icon button after its picture, and a field after the text beside it, so that a caller can tap them. The app
// gave neither a name.
func TestANameTheObserverMadeUpIsNoName(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UIButton", [4]float64{20, 100, 44, 44}, view{"button": true, "label": "trash", "name_from": "image"})
	a.add(0, "UITextField", [4]float64{120, 200, 200, 44}, view{"button": true, "field": true, "label": "Password", "name_from": "row-label"})
	a.add(0, "_UIButtonBarButton", [4]float64{340, 60, 44, 44}, view{"button": true, "label": "Edit", "name_from": "bar-item"})
	got := want(t, a, "error missing-label", "error missing-label Password")
	if f := got.reply.Audit.Findings[0]; !strings.Contains(f.Message, `only a picture named "trash"`) {
		t.Fatalf("%+v", f)
	}
}

// One control is up to three nodes: a cell, the cell's accessibility element and what is drawn in it.
func TestOneControlInThreeNodesIsOneControl(t *testing.T) {
	t.Parallel()
	a := newApp()
	table := a.add(0, "UITableView", [4]float64{0, 0, wide, high}, nil)
	element := a.add(table, "UITableViewCellAccessibilityElement", [4]float64{20, 411.7, 362, 53}, view{"ax": true, "button": true, "label": "Motion"})
	group := a.add(element, "UIAccessibilityElementMockView", [4]float64{20, 411.7, 331.7, 53}, view{"ax": true, "container": true})
	a.add(group, "SwiftUI.AccessibilityNode", [4]float64{34, 424.3, 94.7, 28}, view{"ax": true, "button": true, "statictext": true, "label": "Motion"})
	cell := a.add(table, "UITableViewCell", [4]float64{20, 411.7, 362, 53}, view{"button": true, "label": "Motion"})
	a.add(cell, "_UITableCellAccessoryButton", [4]float64{351.7, 431, 10.3, 14}, view{"button": true, "noint": true, "disabled": true, "label": "chevron"})
	// the back button: the view has no name, the element at its place has
	a.add(0, "UIAccessibilityBackButtonElement", [4]float64{16, 62, 44, 44}, view{"ax": true, "button": true, "label": "Settings"})
	a.add(0, "_UIButtonBarButton", [4]float64{16, 62, 44, 44}, view{"button": true, "id": "BackButton"})
	// a control around a title is named by the title
	a.add(0, "_UINavigationBarTitleControl", [4]float64{150.7, 73.7, 100.7, 20.7}, view{"button": true})
	a.add(0, "UILabel", [4]float64{150.7, 73.7, 100.3, 20.7}, view{"label": "Accessibility", "noint": true})
	if got := want(t, a); got.code != 0 || !got.reply.OK || got.reply.Audit.Controls != 3 || !strings.Contains(got.stdout, `"findings":[]`) {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
}

func TestAnUnnamedButtonInANamedRowIsFound(t *testing.T) {
	t.Parallel()
	a := newApp()
	row := a.add(0, "RowCell", [4]float64{0, 100, wide, 60}, view{"button": true, "label": "Song"})
	more := a.add(row, "UIButton", [4]float64{340, 108, 44, 44}, view{"button": true, "id": "more"})
	// VoiceOver does not read a picture inside a button
	a.add(more, "UIImageView", [4]float64{350, 118, 24, 24}, view{"label": "ellipsis", "noint": true})
	want(t, a, "error missing-label")
}

func TestLabelsThatAreNoWords(t *testing.T) {
	t.Parallel()
	named := func(label string, more view) *app {
		a := newApp()
		more["label"] = label
		a.add(0, "Some.View", [4]float64{20, 100, 100, 50}, more)
		return a
	}
	for _, label := range []string{"ic_star_fill", "settingsButton", "square.and.arrow.up", "btn-close", "star.fill", "close_button", "logo@2x.png"} {
		want(t, named(label, view{"button": true}), "warning label-not-readable "+label)
	}
	// what people, files and places are called
	for _, label := range []string{"Settings", "Add to favorites", "Wi-Fi", "iPhone", "macOS", "john_doe", "johnDoe", "notes.pdf", "example.com", "node.js", "9.41", "Button"} {
		want(t, named(label, view{"button": true}))
	}
	// a picture VoiceOver stops at is named after its file unless the app says more
	for _, label := range []string{"hero_banner", "IMG_2041", "onboardingWelcome", "photo.on.rectangle"} {
		want(t, named(label, view{"ax": true}), "warning label-not-readable "+label)
	}
	want(t, named("hero_banner", view{"ax": true, "statictext": true}))
}

func TestSmallTouchTargets(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UIButton", [4]float64{20, 100, 96.3, 28}, view{"button": true, "label": "Small"})
	a.add(0, "UIButton", [4]float64{20, 200, 43.7, 43.7}, view{"button": true, "label": "Rounded"})
	a.add(0, "UIButton", [4]float64{20, 300, 20, 20}, view{"button": true, "label": "Off", "disabled": true})
	// what the system sizes
	bar := a.add(0, "UINavigationBar", [4]float64{0, 60, wide, 30}, nil)
	a.add(bar, "_UIButtonBarButton", [4]float64{300, 60, 63, 30}, view{"button": true, "label": "Done"})
	a.add(0, "UISwitch", [4]float64{300, 400, 63, 28}, view{"button": true, "label": "Alarm"})
	a.add(0, "UITextField", [4]float64{20, 450, 300, 22}, view{"button": true, "field": true, "label": "Name"})
	// a link in the middle of a text, and one that stands alone
	text := a.add(0, "SwiftUI.AccessibilityNode", [4]float64{20, 500, 320, 86}, view{"ax": true, "statictext": true, "label": "Read more about this"})
	a.add(text, "Link", [4]float64{100, 540, 99, 20}, view{"ax": true, "button": true, "link": true, "label": "about this"})
	a.add(0, "Link", [4]float64{20, 700, 99, 20}, view{"ax": true, "button": true, "link": true, "label": "Terms"})
	got := want(t, a, "warning touch-target Small", "warning touch-target Terms")
	if got.code != 0 || !strings.Contains(got.reply.Audit.Findings[0].Message, "96.3 x 28 points") {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
}

func TestContrast(t *testing.T) {
	t.Parallel()
	a := newApp()
	label := func(name string, y int, h float64, c rgb, more view) {
		if more == nil {
			more = view{}
		}
		more["label"] = name
		a.add(0, "UILabel", [4]float64{20, float64(y), 200, h}, more)
		a.write(y+4, int(h)-8, c)
	}
	label("Black", 100, 20, black, nil)
	label("Grey", 130, 20, grey, nil)
	label("Grey too", 160, 20, grey, nil)
	label("Nearly", 190, 20, rgb{200, 100, 100}, nil)     // 3.84:1
	label("Large", 220, 40, rgb{200, 100, 100}, nil)      // 3.84:1, enough for one tall line
	label("Off", 270, 20, grey, view{"disabled": true})   // WCAG asks nothing of a disabled control
	label("Empty", 300, 20, white, nil)                   // nothing is drawn there
	label("Apple's", 330, 20, rgb{0x8A, 0x8A, 0x8E}, nil) // the secondary label on white
	a.add(0, "UILabel", [4]float64{20, 360, 200, 40}, view{"label": "Two lines"})
	a.write(364, 12, rgb{200, 110, 60}) // 3.65:1
	a.write(384, 12, rgb{200, 110, 60})
	got := want(t, a, "error contrast Grey", "warning contrast Nearly", "info contrast Apple's", "warning contrast Two lines")
	if len(got.reply.Audit.Findings) != 4 || got.code != 1 {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	first := got.reply.Audit.Findings[0]
	if first.Detail == nil || *first.Detail != (lookaudit.Detail{Text: "#AAAAAA", Back: "#FFFFFF", Ratio: 2.32, Need: 4.5}) {
		t.Fatalf("%+v", first.Detail)
	}
	if len(first.Also) != 1 || first.Also[0] != [4]float64{20, 160, 200, 20} {
		t.Fatalf("the second text of the same colours is not in the same finding: %+v", first)
	}
}

// A button's picture needs 3:1, also where the system's own bar lies over the app's.
func TestAPaleIcon(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UITabBar", [4]float64{0, 791, wide, 83}, nil)
	a.add(0, "SwiftUI.AccessibilityNode", [4]float64{270, 795, 44, 44}, view{"ax": true, "button": true, "label": "Budget"})
	a.fill(280, 805, 24, 24, rgb{0xDA, 0xDA, 0xDA})
	a.add(0, "SwiftUI.AccessibilityNode", [4]float64{340, 795, 44, 44}, view{"ax": true, "button": true, "label": "Settings"})
	a.fill(350, 805, 24, 24, rgb{0x80, 0x80, 0x80}) // 3.95:1
	want(t, a, "warning contrast Budget")
}

func TestNoContrastUnderANavigationBar(t *testing.T) {
	t.Parallel()
	a := newApp()
	bar := a.add(0, "UINavigationBar", [4]float64{0, 60, wide, 54}, nil)
	a.add(0, "UILabel", [4]float64{20, 100, 200, 20}, view{"label": "Scrolled away"})
	a.write(104, 12, grey)
	want(t, a)
	a.add(bar, "UILabel", [4]float64{20, 70, 200, 20}, view{"label": "Title"})
	a.write(74, 12, grey)
	want(t, a, "error contrast Title")
}

// No one colour is behind a text on a gradient: the audit does not guess, and does not pass it silently either.
func TestContrastOverAPictureIsSaidToBeUnmeasured(t *testing.T) {
	t.Parallel()
	a := newApp()
	at := [4]float64{20, 100, 200, 20}
	for x := range 200 {
		a.fill(20+x, 100, 1, 20, rgb{byte(x), byte(255 - x), byte(x * 3)})
	}
	a.write(104, 12, white)
	a.add(0, "UILabel", at, view{"label": "On a photo"})
	a.add(0, "UILabel", [4]float64{20, 200, 200, 20}, view{"label": "On the page"})
	a.write(204, 12, black)
	got := want(t, a)
	unmeasured := []lookaudit.Unmeasured{{Label: "On a photo", Why: "over-picture", Frame: at}}
	if r := &got.reply.Audit; got.code != 0 || !got.reply.OK || !slices.Equal(r.Unmeasured, unmeasured) || r.Texts != 2 || r.Measured != 1 {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	got = run(t, a, "0", false, "--audit")
	if got.code != 0 || got.stdout != "✓ nothing found (0 controls checked for labels and touch targets, and the contrast of 1 of 2 texts and icons)\n"+
		"Contrast not measured, over a picture or a gradient: \"On a photo\". Look at it yourself.\n" {
		t.Fatalf("exit %d:\n%s", got.code, got.stdout)
	}
}

// A text in the colour of the page is the worst contrast there is, and the picture shows nothing to measure.
func TestATextNobodyCanSeeIsSaid(t *testing.T) {
	t.Parallel()
	a := newApp()
	for i := range 5 {
		a.add(0, "UILabel", [4]float64{20, float64(100 + 40*i), 200, 20}, view{"label": fmt.Sprint("White ", i)})
	}
	if got := want(t, a); got.code != 0 || len(got.reply.Audit.Unmeasured) != 5 || got.reply.Audit.Unmeasured[0].Why != "nothing-seen" {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	if got := run(t, a, "0", false, "--audit"); !strings.Contains(got.stdout, `at its place: "White 0", "White 1", "White 2" and 2 more.`) {
		t.Fatal(got.stdout)
	}
}

// The tree and the picture of a moving screen are of different moments: what changed between two pictures is read again, three times
// at most, and then said to be moving, not measured.
func TestATextThatNeverStandsStill(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UILabel", [4]float64{20, 100, 200, 20}, view{"label": "Now playing"})
	a.add(0, "UILabel", [4]float64{20, 200, 200, 20}, view{"label": "Artist"})
	a.write(204, 12, grey)
	a.looking = func(look int) {
		a.fill(20, 100, 200, 20, white)
		a.fill(24+3*look, 104, 60, 12, grey)
	}
	got := want(t, a, "error contrast Artist")
	if r := &got.reply.Audit; len(got.asked) != 10 || len(r.Unmeasured) != 1 || r.Unmeasured[0].Label != "Now playing" || r.Unmeasured[0].Why != "moving" {
		t.Fatalf("%d looks: %s", len(got.asked), got.stdout)
	}
	if got := run(t, a, "0", false, "--audit"); !strings.Contains(got.stdout, `Not measured, moving: "Now playing". Audit again when the screen is still`) {
		t.Fatal(got.stdout)
	}
}

func TestAMovementThatEndsIsWaitedFor(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UILabel", [4]float64{20, 100, 200, 20}, view{"label": "Fades in"})
	a.looking = func(look int) {
		if look == 2 {
			a.write(104, 12, grey)
		}
	}
	got := want(t, a, "error contrast Fades in")
	if len(got.asked) != 7 || len(got.reply.Audit.Unmeasured) != 0 {
		t.Fatalf("%d looks: %s", len(got.asked), got.stdout)
	}
}

// The size of a button that grows is not known; that of a button with a spinner in it is.
func TestTheTouchTargetOfAControlThatMoves(t *testing.T) {
	t.Parallel()
	for _, grows := range []bool{true, false} {
		a := newApp()
		button := a.add(0, "UIButton", [4]float64{20, 100, 30, 30}, view{"button": true, "label": "Play"})
		a.looking = func(look int) {
			a.fill(20, 100, 30, 30, white)
			a.fill(22+look, 104, 8, 8, black)
			if grows {
				a.nodes[button]["f"] = [4]float64{20, 100, float64(20 + look), 30}
			}
		}
		if grows {
			got := want(t, a)
			if r := &got.reply.Audit; got.code != 0 || len(r.Unmeasured) != 1 || r.Unmeasured[0].Label != "Play" || r.Unmeasured[0].Why != "moving" {
				t.Fatalf("exit %d: %s", got.code, got.stdout)
			}
		} else {
			want(t, a, "warning touch-target Play")
		}
	}
}

func TestAControlHiddenFromVoiceOver(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UIButton", [4]float64{20, 100, 44, 44}, view{"button": true, "label": "Close", "axhidden": true})
	// a tab bar has two of each tab, one of them hidden
	a.add(0, "_UITabButton", [4]float64{111, 731.3, 94, 54}, view{"button": true, "label": "Cards", "axhidden": true})
	a.add(0, "_UITabButton", [4]float64{111, 731.3, 94, 54}, view{"button": true, "label": "Cards"})
	want(t, a, "warning hidden-control Close")
}

func TestControlsOfOneName(t *testing.T) {
	t.Parallel()
	a := newApp()
	for i := range 3 {
		a.add(0, "UIButton", [4]float64{300, float64(100 + 60*i), 80, 44}, view{"button": true, "label": "Delete"})
	}
	got := want(t, a, "info duplicate-label Delete")
	if f := got.reply.Audit.Findings[0]; got.code != 0 || len(f.Also) != 2 || f.Frame[1] != 100 {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
}

// Under a sheet are a named row, a button with no name beside it and a text; the sheet's own controls are checked.
func TestWhatASheetCoversIsNotChecked(t *testing.T) {
	t.Parallel()
	a := newApp()
	page := a.add(0, "PageView", [4]float64{0, 0, wide, high}, nil)
	row := a.add(page, "UIButton", [4]float64{20, 100, 200, 20}, view{"button": true, "label": "Row"})
	icon := a.add(page, "UIButton", [4]float64{300, 100, 44, 44}, view{"button": true})
	sheet := a.add(0, "SheetView", [4]float64{0, 400, wide, 474}, nil)
	a.add(sheet, "UIButton", [4]float64{20, 420, 80, 20}, view{"button": true, "label": "Done"})
	a.add(sheet, "UIButton", [4]float64{300, 420, 44, 44}, view{"button": true})
	want(t, a, "error missing-label", "error missing-label", "warning touch-target Row", "warning touch-target Done")
	a.covered = []int{row, icon}
	want(t, a, "error missing-label", "warning touch-target Done")
}

// What is another process's, not on the screen, or the system's own window is not the app's fault.
func TestWhatIsNotAudited(t *testing.T) {
	t.Parallel()
	a := newApp()
	small := [4]float64{20, 100, 20, 20}
	a.add(0, "UIButton", small, view{"button": true, "vis": false})
	a.add(0, "UIButton", [4]float64{20, 2000, 20, 20}, view{"button": true})
	a.add(0, "UIButton", small, view{"button": true, "process": "PhotosPicker", "synthetic": "hosted"})
	keys := a.add(-1, "UIRemoteKeyboardWindow", [4]float64{0, 0, wide, high}, nil)
	a.add(keys, "UIButton", small, view{"button": true})
	if got := want(t, a); got.reply.Audit.Controls != 0 {
		t.Fatal(got.stdout)
	}
}

// A pass says the screen was checked, so an audit that could not read all of it does not pass, whatever it found.
func TestAnAuditOfAPartOfTheScreenDoesNotPass(t *testing.T) {
	t.Parallel()
	got := run(t, newApp(), "true", true, "--audit")
	if got.code != 1 || got.reply.OK || got.reply.Error != "expectation" || !strings.Contains(got.reply.Audit.Unchecked, "not checked") || len(got.asked) != 4 {
		t.Fatalf("exit %d after %d looks: %s", got.code, len(got.asked), got.stdout)
	}
	// a part can come back between the two looks: what the first one missed is not hidden from VoiceOver, it was not read
	// "truncated_note" alone: the part is a view service's, whose own marks are not in the reply
	for _, sign := range []string{"ax_skipped", "ax_budget_hit", "truncated_note", "only the first look"} {
		slow := newApp()
		if slow.labelsCut = sign == "only the first look"; !slow.labelsCut {
			slow.leftOut = sign
		}
		if got := audit(t, slow); got.code != 1 || !strings.Contains(got.reply.Message, "was not read") || got.reply.Next != "frostline --device d1 look --audit" {
			t.Errorf("%s: exit %d: %s", sign, got.code, got.stdout)
		}
		if got := run(t, slow, "0", false, "--audit"); got.code != 1 || !strings.HasPrefix(got.stdout, "✗ nothing found") || !strings.Contains(got.stdout, "Not all was checked: ") {
			t.Errorf("%s: exit %d:\n%s", sign, got.code, got.stdout)
		}
	}
}

func TestAnAuditOfAStillScreenTakesFourLooksAndNoOtherArgument(t *testing.T) {
	t.Parallel()
	got := audit(t, newApp())
	picture := func(asked map[string]any) bool { return asked["out"] == "-" && asked["scale"] == "native" }
	if len(got.asked) != 4 || !picture(got.asked[0]) || got.asked[1]["all_labels"] != true || got.asked[2]["raw"] != true || !picture(got.asked[3]) ||
		slices.ContainsFunc(got.asked, func(asked map[string]any) bool { return asked["audit"] != nil }) {
		t.Fatalf("looks: %v", got.asked)
	}
	for _, other := range [][]string{{"--out", "x.png"}, {"--compare", "x.png"}, {"--only", "buttons"}, {"--labels", "3"}, {"--mask", "status-bar"}} {
		got := run(t, newApp(), "0", true, append(other, "--audit")...)
		if got.code != 2 || got.reply.Error != "usage" || !strings.Contains(got.reply.Message, "leave out --") || len(got.asked) != 0 {
			t.Errorf("%v: exit %d: %s", other, got.code, got.stdout)
		}
	}
}

func TestTheWordsForAPerson(t *testing.T) {
	t.Parallel()
	a := newApp()
	a.add(0, "UIButton", [4]float64{20, 100, 44, 44}, view{"button": true})
	a.add(0, "UIButton", [4]float64{20, 200, 30, 30}, view{"button": true, "label": "Mo\x1b[31mre"})
	a.add(0, "UIButton", [4]float64{80, 200, 30, 30}, view{"button": true, "label": "Less"})
	got := run(t, a, "0", false, "--audit")
	lines := strings.Split(strings.TrimSpace(got.stdout), "\n")
	if got.code != 1 || len(lines) != 7 || !strings.HasPrefix(lines[0], "✗ 1 error, 2 warnings (3 controls checked") ||
		!strings.HasPrefix(lines[1], "  error    missing-label") || lines[4] != "How to fix:" || strings.Contains(got.stdout, "\x1b") {
		t.Fatalf("exit %d:\n%s", got.code, got.stdout)
	}
	if got := run(t, newApp(), "0", false, "--audit"); got.code != 0 || !strings.HasPrefix(got.stdout, "✓ nothing found (0 controls checked") {
		t.Fatalf("exit %d:\n%s", got.code, got.stdout)
	}
}

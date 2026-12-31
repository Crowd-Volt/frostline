package main

import (
	"context"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/frames"
	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service/tap"
)

const ms = model.MonotonicNS(time.Millisecond)

// script feeds quietWait one look at the display per read: at is when the record says the screen last changed.
type script struct {
	steps []reading
	reads int
	fail  bool
}

func (s *script) read() (reading, error) {
	if s.fail {
		return reading{}, errors.New("no record")
	}
	i := min(s.reads, len(s.steps)-1)
	s.reads++
	return s.steps[i], nil
}

func look(at model.MonotonicNS, count int64, damage *model.Rect, pending bool) reading {
	return reading{Activity: frames.Activity{At: at, Evidence: model.Activity{Count: count, Damage: damage}}, StatusRows: observe.StatusRows, Pending: pending}
}

// hostTimes is the mapping of a device whose clock is the host's.
var hostTimes = ports.HostClock().HostTime

func wait(t *testing.T, clock *fake.Clock, scaled bool, s *script) (quietResult, time.Duration) {
	t.Helper()
	start := clock.Now()
	onHost := hostTimes
	if scaled {
		onHost = nil // another rate: the record's time proves nothing
	}
	result, err := quietWait(t.Context(), clock, onHost, s.read)
	if err != nil {
		t.Fatal(err)
	}
	return result, time.Duration(clock.Now() - start)
}

var (
	content   = &model.Rect{X: 0, Y: 100, Width: 300, Height: 300}
	statusBar = &model.Rect{X: 0, Y: 20, Width: 402, Height: 30}
	caret     = &model.Rect{X: 40, Y: 160, Width: 2, Height: 30}
)

func TestQuietWaitDoesNotWaitOnAQuietScreen(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(1_000*ms, 5, nil, false)}}
	result, took := wait(t, clock, false, s)
	if result.Waited || s.reads != 1 || took != 0 || result.LastPresent != 9*time.Second {
		t.Fatalf("result %+v, reads %d, took %v", result, s.reads, took)
	}
}

func TestQuietWaitIgnoresARecordTimeInTheFuture(t *testing.T) {
	t.Parallel()
	// min(first.At, now): a record time after the host's now proves nothing, so it counts as a change at once
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(50_000*ms, 5, nil, false)}}
	result, took := wait(t, clock, false, s)
	if !result.Waited || result.LastPresent != 0 || took < tapQuiet {
		t.Fatalf("result %+v took %v: a future record time ended the wait early", result, took)
	}
}

func TestQuietWaitCountsQuietFromTheStartOfTheWait(t *testing.T) {
	t.Parallel()
	// the screen changed 100 ms ago; the quiet time is 250 ms from now, not 150 ms
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(9_900*ms, 5, nil, false)}}
	result, took := wait(t, clock, false, s)
	if !result.Waited || !result.Quiet || took < tapQuiet {
		t.Fatalf("result %+v took %v, want at least %v", result, took, tapQuiet)
	}
}

func TestQuietWaitWaitsForTheContentToStopChanging(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(9_900*ms, 5, nil, false), look(10_030*ms, 6, content, false), look(10_030*ms, 6, content, false)}}
	result, took := wait(t, clock, false, s)
	if !result.Waited || !result.Quiet || took < 2*time.Duration(tapPoll)+tapQuiet-time.Duration(tapPoll) {
		t.Fatalf("result %+v took %v", result, took)
	}
}

func TestQuietWaitIgnoresACaretBlink(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, false)}
	for i := range int64(40) {
		steps = append(steps, look(10_000*ms, 6+i, caret, false)) // every poll a new blink
	}
	result, took := wait(t, clock, false, &script{steps: steps})
	if !result.Waited || !result.Quiet || took > 400*time.Millisecond {
		t.Fatalf("result %+v: a blinking caret held the tap for %v", result, took)
	}
}

func TestQuietWaitIgnoresTheStatusBar(t *testing.T) {
	t.Parallel()
	// the Log In case: the clock and Wi-Fi labels draw in the status rows after launch
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, false)}
	for i := range int64(60) {
		steps = append(steps, look(10_000*ms, 6+i, statusBar, false))
	}
	result, took := wait(t, clock, false, &script{steps: steps})
	if !result.Waited || !result.Quiet || took > 400*time.Millisecond {
		t.Fatalf("result %+v: status bar damage held the tap for %v", result, took)
	}
}

func TestQuietWaitTreatsAJumpOfSeveralUpdatesAsAChange(t *testing.T) {
	t.Parallel()
	// the record keeps only the last update's box: after a jump that box says nothing about the others
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, false), look(10_100*ms, 9, statusBar, false), look(10_100*ms, 9, statusBar, false)}
	_, took := wait(t, clock, false, &script{steps: steps})
	if took < tapPoll+tapQuiet {
		t.Fatalf("took %v: a jump of four updates was taken for status bar damage", took)
	}
}

func TestQuietWaitHoldsWhileAnAnimationRuns(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	// the display last changed 1 s ago, so the age shortcut cannot end it... use a recent change so the loop runs
	s := &script{steps: []reading{look(9_900*ms, 5, nil, true)}}
	result, took := wait(t, clock, false, s)
	if !result.Waited || result.Quiet || took < tapReadyLimit {
		t.Fatalf("result %+v took %v: a running animation ended the wait before the %v limit", result, took, tapReadyLimit)
	}
}

func TestQuietWaitLetsACaretBlinkOutrankAnAnimationFlag(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, true)}
	for i := range int64(40) {
		steps = append(steps, look(10_000*ms, 6+i, caret, true))
	}
	result, took := wait(t, clock, false, &script{steps: steps})
	if !result.Waited || !result.Quiet || took > 800*time.Millisecond {
		t.Fatalf("result %+v: a caret blink with the animation flag held the tap for %v", result, took)
	}
}

func TestQuietWaitStopsAtTheLimit(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, false)}
	for i := range int64(500) {
		steps = append(steps, look(10_000*ms, 6+i*2, content, false)) // never quiet
	}
	result, took := wait(t, clock, false, &script{steps: steps})
	if !result.Waited || result.Quiet || took < tapReadyLimit || took > tapReadyLimit+100*time.Millisecond {
		t.Fatalf("result %+v stopped after %v, want about %v", result, took, tapReadyLimit)
	}
}

func TestQuietWaitObservesTheScreenOnATimeScaledDevice(t *testing.T) {
	t.Parallel()
	// the record's clock is the device's: its age against the host clock proves nothing, so it never shortcuts
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(1_000*ms, 5, nil, false)}}
	result, took := wait(t, clock, true, s)
	if !result.Waited || !result.Quiet || result.LastPresent != -1 || took < tapQuiet {
		t.Fatalf("result %+v took %v", result, took)
	}
}

func TestQuietWaitWithNoTimeInTheRecordObservesToo(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(0, 5, nil, false)}}
	result, took := wait(t, clock, false, s)
	if !result.Waited || !result.Quiet || took < tapQuiet {
		t.Fatalf("result %+v took %v", result, took)
	}
}

func TestQuietWaitWithoutARecordWaitsOutTheLimit(t *testing.T) {
	t.Parallel()
	// as Python's None path: a missing record is never quiet
	clock := fake.NewClock(10_000 * ms)
	result, took := wait(t, clock, false, &script{fail: true})
	if !result.Waited || result.Quiet || result.LastPresent != -1 || took < tapReadyLimit {
		t.Fatalf("result %+v took %v", result, took)
	}
}

func TestQuietWaitStartsAgainAfterAGapInTheRecord(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	flaky := &gappy{good: look(9_900*ms, 5, nil, false), failOn: map[int]bool{3: true}}
	start := clock.Now()
	result, err := quietWait(t.Context(), clock, hostTimes, flaky.read)
	if err != nil || !result.Quiet {
		t.Fatalf("result %+v, %v", result, err)
	}
	if got := time.Duration(clock.Now() - start); got < tapQuiet+2*tapPoll {
		t.Fatalf("took %v: a missing record counted as quiet", got)
	}
}

type gappy struct {
	failOn map[int]bool
	good   reading
	n      int
}

func (g *gappy) read() (reading, error) {
	g.n++
	if g.failOn[g.n] {
		return reading{}, errors.New("torn record")
	}
	return g.good, nil
}

func TestQuietWaitEndsWithItsContext(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	s := &script{steps: []reading{look(9_900*ms, 5, nil, false)}}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := quietWait(ctx, clock, hostTimes, s.read); err == nil {
		t.Fatal("a cancelled call kept waiting")
	}
}

func TestQuietWaitReportsWhatItFound(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	result, _ := wait(t, clock, false, &script{steps: []reading{look(9_900*ms, 5, nil, false)}})
	if !result.Waited || !result.Quiet || result.Wait < tapQuiet || result.LastPresent != 100*time.Millisecond {
		t.Fatalf("quiet wait = %+v", result)
	}
	clock = fake.NewClock(10_000 * ms)
	result, _ = wait(t, clock, false, &script{steps: []reading{look(9_900*ms, 5, nil, true)}})
	if !result.Waited || result.Quiet || result.Wait < tapReadyLimit {
		t.Fatalf("limit wait = %+v", result)
	}
}

func TestCaretBlinkIsThinAndShort(t *testing.T) {
	t.Parallel()
	cases := map[string]struct {
		damage *model.Rect
		want   bool
	}{
		"none":              {nil, false},
		"caret":             {&model.Rect{Width: 2, Height: 30}, true},
		"caret lying down":  {&model.Rect{Width: 30, Height: 2}, true},
		"thin but too long": {&model.Rect{Width: 2, Height: 300}, false},
		"short but wide":    {&model.Rect{Width: 40, Height: 40}, false},
		"whole screen":      {&model.Rect{Width: 402, Height: 874}, false},
	}
	for name, c := range cases {
		var mask caretMask
		if got := mask.blink(c.damage); got != c.want {
			t.Errorf("%s: blink = %v, want %v", name, got, c.want)
		}
	}
}

func TestCaretMaskIsTheFirstThinBoxAndLaterBlinksMustFitIt(t *testing.T) {
	t.Parallel()
	var mask caretMask
	first := &model.Rect{X: 100, Y: 300, Width: 2, Height: 20}
	if !mask.blink(first) {
		t.Fatal("the first thin box is the caret")
	}
	if !mask.blink(&model.Rect{X: 100, Y: 300, Width: 2, Height: 20}) {
		t.Fatal("the same box again is a blink")
	}
	if !mask.blink(&model.Rect{X: 99, Y: 299, Width: 3, Height: 22}) {
		t.Fatal("a box within the slack of the mask is a blink")
	}
	if mask.box.Width > blinkThin || mask.box.Height > blinkLong {
		t.Fatalf("the mask grew past the caret limits: %+v", mask)
	}
	// another thin box elsewhere is something else changing, not the caret
	if mask.blink(&model.Rect{X: 300, Y: 600, Width: 2, Height: 20}) {
		t.Fatal("a thin box far from the caret was taken for it")
	}
	// just outside the slack
	if mask.blink(&model.Rect{X: 90, Y: 300, Width: 2, Height: 20}) {
		t.Fatal("a box 10 points left of the mask was taken for the caret")
	}
}

func TestCaretMaskStopsGrowingAtTheCaretLimits(t *testing.T) {
	t.Parallel()
	var mask caretMask
	if !mask.blink(&model.Rect{X: 100, Y: 300, Width: 4, Height: 60}) {
		t.Fatal("a 4 by 60 box is a caret")
	}
	// inside the slack of the mask, but the union would be 4 by 64+: too tall for a caret
	if mask.blink(&model.Rect{X: 100, Y: 302, Width: 4, Height: 62}) {
		t.Fatal("a box that grows the mask past 64 was taken for the caret")
	}
}

func TestQuietWaitIsBrokenByAThinBoxAwayFromTheCaret(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(10_000 * ms)
	steps := []reading{look(9_900*ms, 5, nil, false), look(10_000*ms, 6, caret, false)}
	other := &model.Rect{X: caret.X + 200, Y: caret.Y + 200, Width: caret.Width, Height: caret.Height}
	for i := range int64(120) { // more than the limit's worth of polls
		steps = append(steps, look(10_000*ms, 7+i, other, false)) // a second thin box, elsewhere, every poll
	}
	result, took := wait(t, clock, false, &script{steps: steps})
	if result.Quiet || took < tapReadyLimit {
		t.Fatalf("result %+v after %v: thin boxes away from the caret were ignored as blinks", result, took)
	}
}

func targetTree(t *testing.T, nodes string) validated.Tree {
	t.Helper()
	checked, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[` + nodes + `]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	return tree
}

const (
	logIn800 = `{"i":1,"p":-1,"cls":"UIButton","label":"Log In","vis":true,"c":[201,800],"f":[24,776,354,44],"button":true}`
	logIn790 = `{"i":1,"p":-1,"cls":"UIButton","label":"Log In","vis":true,"c":[201,790],"f":[24,766,354,44],"button":true}`
	signUp   = `{"i":1,"p":-1,"cls":"UIButton","label":"Sign Up","vis":true,"c":[201,700],"f":[24,676,354,44],"button":true}`
)

func resolveWith(t *testing.T, trees []string, quiet quietResult, label string) (model.Point, *tap.Ready, error) {
	t.Helper()
	read := 0
	e := &tapEvidence{tapReady: true, ready: &tap.Ready{}, session: hostfacts.ControlSession{Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}}
	e.treeOf = func(context.Context) (validated.Tree, error) {
		tree := targetTree(t, trees[min(read, len(trees)-1)])
		read++
		return tree, nil
	}
	e.quietOf = func(context.Context) (quietResult, error) { return quiet, nil }
	args := &schema.TapArgs{Text: &label}
	point, err := e.resolveTarget(t.Context(), args)
	return point, e.ready, err
}

func TestResolveAfterAWaitTapsWhereTheTargetIsNow(t *testing.T) {
	t.Parallel()
	point, ready, err := resolveWith(t, []string{logIn800, logIn790}, quietResult{Waited: true, Quiet: true, Wait: 400 * time.Millisecond}, "Log In")
	if err != nil || point.Y != 790 {
		t.Fatalf("point = %+v, err = %v; want the moved target at 790", point, err)
	}
	if !ready.Waited || !ready.Quiet || ready.WaitMS != 400 {
		t.Fatalf("ready = %+v", ready)
	}
}

func TestResolveAfterAWaitDoesNotTapAVanishedTargetsOldPlace(t *testing.T) {
	t.Parallel()
	point, _, err := resolveWith(t, []string{logIn800, signUp}, quietResult{Waited: true, Quiet: true}, "Log In")
	if err == nil {
		t.Fatalf("tapped %+v where the target used to be", point)
	}
	var failure model.CommandError
	if !errors.As(err, &failure) || failure.Effect != model.EffectNone {
		t.Fatalf("err = %v, want a not-found with no effect", err)
	}
}

func TestResolveWithoutAWaitReadsOnce(t *testing.T) {
	t.Parallel()
	point, ready, err := resolveWith(t, []string{logIn800, logIn790}, quietResult{}, "Log In")
	if err != nil || point.Y != 800 || ready.Waited {
		t.Fatalf("point %+v, ready %+v, err %v", point, ready, err)
	}
}

func TestResolveDoesNotWaitForATransientTarget(t *testing.T) {
	t.Parallel()
	snackbar := `{"i":1,"p":-1,"cls":"RCTSnackbarView","label":"Undo","vis":true,"c":[201,700],"f":[24,676,354,44],"button":true}`
	waited := false
	e := &tapEvidence{tapReady: true, ready: &tap.Ready{}, session: hostfacts.ControlSession{Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}}
	e.treeOf = func(context.Context) (validated.Tree, error) { return targetTree(t, snackbar), nil }
	e.quietOf = func(context.Context) (quietResult, error) { waited = true; return quietResult{Waited: true}, nil }
	label := "Undo"
	if _, err := e.resolveTarget(t.Context(), &schema.TapArgs{Text: &label}); err != nil || waited {
		t.Fatalf("waited %v for a snackbar, err %v", waited, err)
	}
}

func TestAClockWithNoStatusBarIsTheApps(t *testing.T) {
	t.Parallel()
	// a full-screen HUD timer: no status-bar class and no Wi-Fi or battery item, so its tick is a change
	hud := targetTree(t, `{"i":0,"p":-1,"cls":"UILabel","label":"0:42","vis":true,"c":[68,20],"f":[40,10,56,22]},
		{"i":1,"p":-1,"cls":"UILabel","label":"Score","vis":true,"c":[201,300],"f":[24,280,354,44]}`)
	tick := targetTree(t, `{"i":0,"p":-1,"cls":"UILabel","label":"0:43","vis":true,"c":[68,20],"f":[40,10,56,22]},
		{"i":1,"p":-1,"cls":"UILabel","label":"Score","vis":true,"c":[201,300],"f":[24,280,354,44]}`)
	if hud.Signature() == tick.Signature() {
		t.Fatal("a ticking HUD timer did not change the tree signature")
	}
	// with a status-bar class node beside it, the same clock is the status bar's
	bar := func(clock string) validated.Tree {
		return targetTree(t, `{"i":0,"p":-1,"cls":"UILabel","label":"`+clock+`","vis":true,"c":[68,20],"f":[40,10,56,22]},
			{"i":1,"p":-1,"cls":"_UIStatusBarTimeItemView","label":"","vis":true,"c":[300,20],"f":[280,10,40,22]},
			{"i":2,"p":-1,"cls":"UILabel","label":"Score","vis":true,"c":[201,300],"f":[24,280,354,44]}`)
	}
	first, second := bar("9:41"), bar("9:42")
	if first.Signature() != second.Signature() {
		t.Fatal("a clock beside a status bar changed the tree signature")
	}
}

func TestTreeSignatureIsTheAppsNotTheStatusBars(t *testing.T) {
	screen := func(clock, value, hidden string) [32]byte {
		tree := targetTree(t, `{"i":0,"p":-1,"cls":"UISwitch","label":"Wi-Fi sync","value":"`+value+`","vis":true,"c":[201,800],"f":[24,776,354,44]},
			{"i":1,"p":-1,"cls":"UILabel","label":"`+clock+`","vis":true,"c":[68,31],"f":[40,20,56,22]},
			{"i":2,"p":-1,"cls":"UILabel","label":"3 of 3 Wi-Fi bars","vis":true,"c":[330,31],"f":[300,20,60,22]},
			{"i":3,"p":-1,"cls":"UILabel","label":"`+hidden+`","vis":false,"c":[201,400],"f":[24,380,354,44]}`)
		return tree.Signature()
	}
	base := screen("5:57 PM", "0", "a")
	if base != screen("5:58 PM", "0", "a") {
		t.Fatal("a ticking clock changed the tree signature")
	}
	if base != screen("5:57 PM", "0", "b") {
		t.Fatal("a hidden element changed the tree signature")
	}
	if base == screen("5:57 PM", "1", "a") {
		t.Fatal("a switch that changed its value did not change the tree signature")
	}
}

// displayDir is a frames directory with a real display page (a presentation record and an activity record) and an
// animation-pending file, read through the real decoders.
type displayDir struct {
	t    *testing.T
	path string
}

func newDisplayDir(t *testing.T) *displayDir {
	t.Helper()
	return &displayDir{t: t, path: t.TempDir()}
}

// set rewrites the page: the activity count, its time and box, and the animation flag ("" removes the file).
func (d *displayDir) set(count, at uint64, box [4]int32, animation string) {
	d.t.Helper()
	page := make([]byte, 4096)
	copy(page, "FLPR")
	binary.LittleEndian.PutUint32(page[4:], 1)
	binary.LittleEndian.PutUint64(page[16:], count+1)
	binary.LittleEndian.PutUint64(page[24:], at)
	act := page[192:]
	copy(act, "FLAC")
	binary.LittleEndian.PutUint32(act[4:], 1)
	binary.LittleEndian.PutUint64(act[16:], count)
	binary.LittleEndian.PutUint64(act[24:], at)
	for i, v := range box {
		binary.LittleEndian.PutUint32(act[32+4*i:], uint32(v)) //nolint:gosec // an encoded signed field
	}
	if err := os.WriteFile(filepath.Join(d.path, "display.present"), page, 0o600); err != nil {
		d.t.Fatal(err)
	}
	name := filepath.Join(d.path, "animation-pending")
	if animation == "" {
		_ = os.Remove(name)
		return
	}
	if err := os.WriteFile(name, []byte(animation), 0o600); err != nil {
		d.t.Fatal(err)
	}
}

func (d *displayDir) open() *guest.Directory {
	d.t.Helper()
	state := filepath.Dir(d.path)
	anchor, err := os.Open(state) //nolint:gosec // a test folder
	if err != nil {
		d.t.Fatal(err)
	}
	d.t.Cleanup(func() { _ = anchor.Close() })
	dir, err := guest.OpenPath(d.t.Context(), anchor, model.NewHostPath(state), model.NewGuestPath(d.path), uint32(os.Getuid())) //nolint:gosec // a user id
	if err != nil {
		d.t.Fatal(err)
	}
	d.t.Cleanup(func() { _ = dir.Close() })
	return dir
}

func TestReadDisplaySetsTheAnimationFlagFromTheRealRecord(t *testing.T) {
	t.Parallel()
	d := newDisplayDir(t)
	d.set(7, 5_000_000_000, [4]int32{0, 300, 100, 100}, "1\n")
	got, err := readDisplay(t.Context(), d.open(), 402, 874)
	if err != nil || !got.Pending || !got.Activity.Evidence.AnimationPending || got.Activity.Evidence.Count != 7 {
		t.Fatalf("reading = %+v, %v: the flag must come from the animation-pending file", got, err)
	}
	d.set(7, 5_000_000_000, [4]int32{0, 300, 100, 100}, "")
	got, err = readDisplay(t.Context(), d.open(), 402, 874)
	if err != nil || got.Pending {
		t.Fatalf("reading = %+v, %v: no file is no animation", got, err)
	}
}

func TestQuietWaitHoldsOnTheRealAnimationFlag(t *testing.T) {
	t.Parallel()
	d := newDisplayDir(t)
	clock := fake.NewClock(10_000 * ms)
	dir := d.open()
	d.set(7, 9_900_000_000, [4]int32{0, 300, 100, 100}, "1\n") // changed 100 ms ago, an animation running, nothing drawing
	read := func() (reading, error) { return readDisplay(t.Context(), dir, 402, 874) }
	start := clock.Now()
	result, err := quietWait(t.Context(), clock, hostTimes, read)
	if err != nil || !result.Waited || result.Quiet || time.Duration(clock.Now()-start) < tapReadyLimit {
		t.Fatalf("result %+v, %v: the real animation flag did not hold the wait", result, err)
	}
}

func TestQuietWaitEndsWhenTheRealAnimationFlagGoesAway(t *testing.T) {
	t.Parallel()
	d := newDisplayDir(t)
	clock := fake.NewClock(10_000 * ms)
	dir := d.open()
	d.set(7, 9_900_000_000, [4]int32{0, 300, 100, 100}, "1\n")
	polls := 0
	read := func() (reading, error) {
		polls++
		if polls == 4 {
			d.set(7, 9_900_000_000, [4]int32{0, 300, 100, 100}, "0\n") // the animation ended
		}
		return readDisplay(t.Context(), dir, 402, 874)
	}
	result, err := quietWait(t.Context(), clock, hostTimes, read)
	if err != nil || !result.Quiet || result.Wait >= tapReadyLimit {
		t.Fatalf("result %+v, %v", result, err)
	}
}

func TestQuietWaitIgnoresRealStatusBarDamage(t *testing.T) {
	t.Parallel()
	d := newDisplayDir(t)
	clock := fake.NewClock(10_000 * ms)
	dir := d.open()
	count := uint64(7)
	d.set(count, 9_900_000_000, [4]int32{0, 20, 402, 30}, "")
	polls := 0
	read := func() (reading, error) {
		polls++
		if polls > 1 {
			count++
			d.set(count, 10_000_000_000, [4]int32{0, 20, 402, 30}, "") // the clock redraws on every poll
		}
		return readDisplay(t.Context(), dir, 402, 874)
	}
	result, err := quietWait(t.Context(), clock, hostTimes, read)
	if err != nil || !result.Quiet || result.Wait > 400*time.Millisecond {
		t.Fatalf("result %+v, %v: status bar damage through the real decoder held the tap", result, err)
	}
}

// A record that keeps counting for two seconds after a touch that drew nothing holds the activity wait to its limit; the pixel
// watch sees a still screen and lets the tap go after the quiet time.
func TestPixelWatchEndsWhereTheRecordKeepsCounting(t *testing.T) {
	t.Parallel()
	busy := &script{steps: []reading{look(9_900*ms, 5, content, false)}}
	for i := int64(6); i < 100; i++ {
		busy.steps = append(busy.steps, look(10_000*ms, i, content, false))
	}
	still := func() (reading, error) { return look(0, 0, nil, false), nil }

	clock := fake.NewClock(10_000 * ms)
	started := clock.Now()
	result, err := quietWatch(t.Context(), clock, hostTimes, busy.read, still)
	if err != nil {
		t.Fatal(err)
	}
	if took := time.Duration(clock.Now() - started); !result.Quiet || !result.Pixels || took > 400*time.Millisecond {
		t.Fatalf("pixel watch of a still screen: %+v after %v", result, took)
	}

	clock = fake.NewClock(10_000 * ms)
	busy.reads = 0
	slow, err := quietWait(t.Context(), clock, hostTimes, busy.read)
	if err != nil {
		t.Fatal(err)
	}
	if slow.Quiet || slow.Pixels {
		t.Fatalf("the record keeps counting, the activity wait must run to its limit: %+v", slow)
	}
}

// A screen that is still changing keeps the pixel watch waiting, and a screen that has not changed for the age shortcut needs
// no capture at all.
func TestPixelWatchWaitsForMovingPixelsAndSkipsAQuietScreen(t *testing.T) {
	t.Parallel()
	moving := 0
	pixels := func() (reading, error) {
		moving++
		return look(0, int64(moving), content, false), nil // every capture differs from the one before
	}
	clock := fake.NewClock(10_000 * ms)
	busy := &script{steps: []reading{look(9_950*ms, 5, content, false)}}
	result, err := quietWatch(t.Context(), clock, hostTimes, busy.read, pixels)
	if err != nil || result.Quiet {
		t.Fatalf("moving pixels: %+v, %v", result, err)
	}

	captures := 0
	counted := func() (reading, error) { captures++; return look(0, 0, nil, false), nil }
	old := &script{steps: []reading{look(1_000*ms, 5, nil, false)}}
	result, err = quietWatch(t.Context(), fake.NewClock(10_000*ms), hostTimes, old.read, counted)
	if err != nil || result.Waited || captures != 0 {
		t.Fatalf("a quiet screen: %+v, %d captures, %v", result, captures, err)
	}
}

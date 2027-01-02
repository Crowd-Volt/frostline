//go:build linux

package reviewflow

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode/artifacts"
	"frostline/domain/observe"
	"frostline/review"
	"frostline/review/reviewtest"
)

func shop() reviewtest.Shown {
	return reviewtest.Shown{reviewtest.Title("Shop"), reviewtest.Text("Bread", 20, 120), reviewtest.Button("Cart", 40, 300, reviewtest.Blue())}
}

func cart(line string) reviewtest.Shown {
	return reviewtest.Shown{reviewtest.Title("Your cart"), reviewtest.Text(line, 20, 120), reviewtest.Button("Pay", 40, 300, reviewtest.Green())}
}

// buildOf is how one build answers the steps "tap Cart".
type buildOf struct {
	fails    string   // the steps stop here
	troubles string   // a JSON list
	ran      string   // a JSON list of lists: what the app says ran
	logged   []string // what the system's log has of it: before the input, after it
	second   reviewtest.Shown
	later    reviewtest.Shown // what comes in its third play and after, nil: the same
	effect   float64
	plays    int
	crashes  bool // the app ends after the tap
	noStart  bool // the app ends before its first screen
	ownCheck bool // Frostline's own check of its files ends the start
	smooth   bool // its motion is read well as it comes
}

// box is a Frostline that keeps recordings in a real store and has no phones.
type box struct {
	ranAt    map[string]time.Time // when the last play on each phone began
	t        *testing.T
	builds   map[string]*buildOf
	on       map[string]string // what runs on each phone
	paths    map[string]string // where each added app lies
	root     string
	calls    []string
	most     int // how many phones may be up at once, 0: any
	loseRuns int // so many runs lose their phone
	ownCheck int // in so many runs Frostline's own check of its files ends the app
	runs     int
	mu       sync.Mutex
}

var (
	markText = regexp.MustCompile(`console\.log\("(review [0-9a-f]+)"`)
	placesAt = regexp.MustCompile(`const __places(?:: any)? = ([^;\n]*(?:"[^"]*")?);`)
	untilAt  = regexp.MustCompile(`const __until = (\w+),`)
)

func newBox(t *testing.T, builds map[string]*buildOf) *box {
	t.Helper()
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	root, err := storeRoot()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, "out", artifacts.Workspace), 0o700); err != nil {
		t.Fatal(err)
	}
	return &box{t: t, root: root, builds: builds, on: map[string]string{}, ranAt: map[string]time.Time{}}
}

type logLine struct {
	when  time.Time
	names string
}

// logs is what a release build leaves in the system's log: a line of an earlier play, then what ran before the input and after it.
func (q *buildOf) logs(at time.Time) []logLine {
	if q == nil || q.logged == nil {
		return nil
	}
	return []logLine{{at.Add(-time.Hour), "stale"}, {at.Add(10 * time.Millisecond), q.logged[0]}, {at.Add(90 * time.Millisecond), q.logged[1]}}
}

func said(v any) []byte { data, _ := json.Marshal(v); return data }

func (b *box) keep(run string, r *reviewtest.Recording) {
	source := filepath.Join(b.root, "out", artifacts.Workspace, run+strconv.Itoa(len(b.calls)))
	if err := os.WriteFile(source, r.Tar(), 0o600); err != nil {
		b.t.Error(err)
	}
	if _, err := artifacts.Publish(b.root, source, "recording", run, "", artifacts.MaxArtifact); err != nil {
		b.t.Error(err)
	}
}

func (b *box) front(_ context.Context, stdin string, argv ...string) ([]byte, int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.calls = append(b.calls, strings.Join(argv, " "))
	if len(argv) == 0 {
		return nil, 2, nil
	}
	if argv[0] == "app" {
		apps := []map[string]string{}
		for name, path := range b.paths {
			apps = append(apps, map[string]string{"name": name, "path": path})
		}
		return said(map[string]any{"apps": apps}), 0, nil
	}
	if argv[0] == "version" {
		return said(map[string]any{"ok": true, "version": "9.9", "kit_content": "abc"}), 0, nil
	}
	device, words := argv[1], argv[2:]
	switch words[0] {
	case "up", "relaunch":
		app := b.on[device]
		if words[0] == "up" {
			app = words[1]
			if b.most > 0 && len(b.on) >= b.most {
				return said(map[string]any{"ok": false, "error": "full", "message": "no room for another phone"}), 1, nil
			}
			b.on[device] = app
		} else if n := slices.Index(words, "--app"); n > 0 {
			app = words[n+1]
			b.on[device] = app
		}
		if q := b.builds[app]; q != nil && q.ownCheck {
			return said(map[string]any{"ok": false, "error": "launch-failed", "why": "own-check", "next": "frostline down",
				"message": "app exited before first UI: Frostline ended it: its own check of the files a phone starts from failed: a file differs"}), 1, nil
		}
		if q := b.builds[app]; q != nil && q.noStart {
			return said(map[string]any{"ok": false, "error": "launch-failed", "message": "app exited before first UI"}), 1, nil
		}
	case "down":
		delete(b.on, device)
	case "status":
		app, up := b.on[device]
		if !up {
			return said(map[string]any{"ok": false, "error": "no-session", "message": "nothing is up"}), 1, nil
		}
		exit := map[string]any{}
		if q := b.builds[app]; q != nil && q.ownCheck {
			exit = map[string]any{"pid": 70, "exit_signal": "SIGTERM", "killed_by": observe.OwnCheck, "own_check": "a file differs"}
		}
		return said(map[string]any{"ok": true, "state": "ready", "app_alive": !strings.HasSuffix(app, "!"), "app_exit": exit, "app": map[string]any{"receipt_sha256": "sum of " + strings.TrimSuffix(app, "!"), "bundle_id": "dev.shop"},
			"device_type": map[string]any{"name": "iPhone 17", "points": []int{reviewtest.W, reviewtest.H}}}), 0, nil
	case "logs":
		lines := []string{}
		for _, l := range b.builds[b.on[device]].logs(b.ranAt[device]) {
			lines = append(lines, l.when.UTC().Format(ranTime)+" App[7:8] [javascript] "+ranLine+l.names)
		}
		return said(map[string]any{"ok": true, "lines": lines, "truncated": false}), 0, nil
	case "run":
		b.ranAt[device] = time.Now()
		out, code := b.run(device, stdin)
		return out, code, nil
	}
	return said(map[string]any{"ok": true}), 0, nil
}

func (b *box) run(device, script string) ([]byte, int) {
	b.runs++
	run := fmt.Sprintf("r-%012d", b.runs)
	if b.loseRuns > 0 {
		b.loseRuns--
		delete(b.on, device)
		return said(map[string]any{"ok": false, "run_id": run, "error": "no-session", "message": "no app is running", "stdout": ""}), 1
	}
	q := b.builds[b.on[device]]
	if q == nil {
		return nil, 1
	}
	if b.ownCheck > 0 {
		b.ownCheck--
		q = &buildOf{second: q.second, crashes: true, ownCheck: true}
	}
	second := q.second
	if q.plays++; q.plays > 2 && q.later != nil {
		second = q.later
	}
	mark := markText.FindStringSubmatch(script)[1]
	stepped, short := placesAt.FindStringSubmatch(script)[1] != "null", untilAt.FindStringSubmatch(script)[1] != "null"
	b.keep(run, reviewtest.Still(shop()))
	tap := reviewtest.To(shop(), second)
	if q.crashes {
		tap = reviewtest.Still(shop())
	}
	switch {
	case stepped:
		tap.Slide = []float64{1, 0.8, 0.5, 0.3, 0.1, 0, 0}
	case q.smooth:
		tap.Slide = []float64{1, 0.95, 0.85, 0.7, 0.55, 0.4, 0.27, 0.17, 0.1, 0.05, 0.02, 0, 0}
	default: // a busy computer reads few of the frames
		tap.Slide = []float64{1, 0.5, 0, 0}
	}
	b.keep(run, tap)
	tale := fmt.Sprintf(`{"short":%t,"at":[[100,320]],"did":[{"verb":"tap","target":"Cart"}],"effect":[%g],"began":[%d],"ran":%s,"troubles":%s}`, short, q.effect, b.ranAt[device].Add(50*time.Millisecond).UnixMilli(), pick(q.ran, "[]"), pick(q.troubles, "[]"))
	reply := map[string]any{"ok": true, "run_id": run, "stdout": "a line of the steps\n" + mark + tale + "\n"}
	switch {
	case q.crashes:
		b.on[device] += "!"
		b.builds[b.on[device]] = q
		reply["ok"], reply["error"], reply["message"] = false, "launch-failed", "the app is not running"
	case q.fails != "":
		reply["ok"], reply["error"], reply["message"] = false, "script-error", q.fails
	case !short:
		b.keep(run, reviewtest.Still(second))
	}
	return said(reply), 0
}

func request(meant ...string) *Request {
	return &Request{Name: "Buy", Before: "Old", After: "New", File: "buy.yaml", SHA256: strings.Repeat("a", 64), Meant: append([]string{}, meant...), Rounds: []string{},
		Steps: Steps{Name: "Buy", Body: "(d) => { d.tap(\"Cart\"); }", Count: 1}}
}

// review plays a request on the box and answers what it wrote.
func (b *box) review(r *Request) (*review.Answer, string, error) {
	b.t.Helper()
	job, err := Open(r, "/opt/frostline")
	if err != nil {
		b.t.Fatal(err)
	}
	job.Play(b.t.Context(), b.front)
	s, done := job.state()
	if !done {
		b.t.Fatal("the job did not say how it ended")
	}
	if len(b.on) != 0 {
		b.t.Errorf("phones left up: %v", b.on)
	}
	left, err := artifacts.OfRun(b.root, fmt.Sprintf("r-%012d", 1))
	if err != nil || len(left) != 0 {
		b.t.Errorf("recordings left in the store: %v %v", left, err)
	}
	folder, err := job.collect(&s)
	if err != nil {
		return nil, "", err
	}
	a, err := Read(folder)
	if err != nil {
		b.t.Fatal(err)
	}
	return a, folder, nil
}

func TestTheSameBuildTwice(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": {second: cart("Two pears"), effect: 45}})
	a, folder, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if len(a.Differences) != 0 || a.Before.Plays != 2 || a.After.Plays != 2 || len(a.Motions) != 1 || !a.Motions[0].Stepped || len(a.Times) != 1 {
		t.Errorf("%+v", a)
	}
	if a.Before.App != "sha256:sum of Old" || a.After.App != "sha256:sum of New" || a.Kit.Version != "9.9" || a.Proof.Level != "kept" || a.Device != "iPhone 17" {
		t.Errorf("which builds, which kit: %+v %+v %+v", a.Before, a.After, a.Kit)
	}
	for _, side := range []review.Side{a.Before, a.After} {
		if len(side.Kept) != 6 {
			t.Errorf("%d recordings", len(side.Kept))
		}
		for _, k := range side.Kept {
			data, err := os.ReadFile(filepath.Join(folder, k.File)) // #nosec G304 -- the answer this test wrote
			if err != nil || review.SumOf(data) != k.SHA256 {
				t.Errorf("%s: %v, or another sum", k.File, err)
			}
		}
	}
	for _, s := range a.Screens {
		for _, name := range []*string{s.Before, s.After} {
			if _, err := os.Stat(filepath.Join(folder, deref(name))); name == nil || err != nil {
				t.Errorf("no picture: %v", err)
			}
		}
	}
}

// Without the movement, a flow in which nothing differs is played once: a second play only sees a difference again, and two more of the old version
// whether it does that by itself.
func TestAQuietFlowWithoutItsMovementIsPlayedOnce(t *testing.T) {
	for name, q := range map[string]struct {
		now   buildOf
		plays int
	}{
		"nothing differs":       {buildOf{second: cart("Two pears"), effect: 45}, 1},
		"a text is another one": {buildOf{second: cart("Three pears"), effect: 45}, 2},
		"the new side stops":    {buildOf{second: cart("Two pears"), effect: 45, fails: "nothing with that name"}, 2},
	} {
		b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": &q.now})
		r := request()
		r.Still = true
		a, _, err := b.review(r)
		if err != nil {
			t.Fatal(err)
		}
		if a.Before.Plays != q.plays*q.plays || a.After.Plays != q.plays || (len(a.Differences) == 0) != (q.plays == 1) || !slices.Contains(a.NotLooked, "How the screens move") {
			t.Errorf("%s: %d and %d plays, %+v %q", name, a.Before.Plays, a.After.Plays, a.Differences, a.NotLooked)
		}
		// One play cannot see what comes only now and then, and the answer says so.
		if slices.Contains(a.NotLooked, "What comes only now and then: each version was played once") != (q.plays == 1) {
			t.Errorf("%s: %d plays, and not looked at: %q", name, q.plays, a.NotLooked)
		}
	}
}

// A motion that is the same on both sides as it comes is not played frame by frame: that takes most of a review's time.
func TestAMotionThatIsClearAsItComesIsNotPlayedFrameByFrame(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40, smooth: true}, "New": {second: cart("Two pears"), effect: 45, smooth: true}})
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if len(a.Differences) != 0 || a.Before.Plays != 2 || a.After.Plays != 2 || len(a.Motions) != 1 || a.Motions[0].Stepped || a.Motions[0].After.Glide == 0 ||
		slices.Contains(a.NotLooked, "How the screens move") {
		t.Errorf("%+v", a)
	}
	for _, k := range a.After.Kept {
		if k.Stepped {
			t.Errorf("%+v went frame by frame", k)
		}
	}
}

func TestWhatChangedIsSaidInBothForms(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": {second: cart("Three pears"), effect: 45}})
	a, folder, err := b.review(request("Pay"))
	if err != nil {
		t.Fatal(err)
	}
	s := Short(a, folder)
	if by := a.Screens[1].By; by == nil || by.Label != "Cart" || by.Frame == nil || by.Point != [2]float64{100, 320} {
		t.Errorf("the tap landed on %+v", by)
	}
	if got := fmt.Sprint(a.Screens[1].Words); got != "[[Your cart Two pears Pay] [Your cart Three pears Pay]]" {
		t.Errorf("the words: %s", got)
	}
	if len(s.Surprises) != 1 || s.Surprises[0].Screen != "Your cart" || len(s.Surprises[0].Pictures) != 2 || !strings.HasPrefix(s.Says, "1 surprise") {
		t.Fatalf("%+v", s)
	}
	text := Text(a, folder)
	for _, want := range []string{"1 surprise", "on “Your cart”", "Nothing changed at: Pay", "Old (sum of Old)", folder} {
		if !strings.Contains(text, want) {
			t.Errorf("%q is not in\n%s", want, text)
		}
	}
}

// What the old version does by itself now and then can come twice on the new one by chance. Before it is a surprise, the old version is played twice more.
func TestASurpriseIsHeldAgainstTwoMorePlaysOfTheOldVersion(t *testing.T) {
	for name, q := range map[string]struct {
		later     reviewtest.Shown
		surprises int
	}{
		"the old one does it too": {cart("Three pears"), 0},
		"the old one never does":  {nil, 1},
	} {
		b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), later: q.later, effect: 40, smooth: true}, "New": {second: cart("Three pears"), effect: 45, smooth: true}})
		a, folder, err := b.review(request())
		if err != nil {
			t.Fatal(err)
		}
		if a.Count(review.Surprise) != q.surprises || a.Before.Plays != 4 || a.After.Plays != 2 {
			t.Errorf("%s: %d and %d plays, %+v", name, a.Before.Plays, a.After.Plays, a.Differences)
		}
		if slices.ContainsFunc(a.Differences, func(d review.Difference) bool { return d.Once }) {
			t.Errorf("%s: the old version did it: %+v", name, a.Differences)
		}
		if held, err := check(folder, nil); err != nil || !held.OK {
			t.Errorf("%s: the answer does not hold: %+v %v", name, held, err)
		}
	}
}

// An app may say which parts of it ran. The answer has it by the screen it ran on the way to, and it is made again from the plays.
func TestWhatTheNewAppSaysRanIsInTheAnswer(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), smooth: true}, "New": {second: cart("Two pears"), smooth: true, ran: `["p1","p2 p3","beyond"]`}})
	a, folder, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if got := fmt.Sprint(a.Ran); got != "[[p1] [p2 p3]]" {
		t.Errorf("%s", got)
	}
	if held, err := check(folder, nil); err != nil || !held.OK {
		t.Errorf("the answer does not hold: %+v %v", held, err)
	}
}

// A release build's names are only in the system's log, which has far more in it than a script may read.
func TestWhatAReleaseBuildSaysRanIsReadFromItsWholeLog(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), smooth: true}, "New": {second: cart("Two pears"), smooth: true, logged: []string{"p1 on", "on p2 p1"}}})
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if got := fmt.Sprint(a.Ran); got != "[[p1 on] [p2]]" {
		t.Errorf("%s", got)
	}
}

func TestTheHeadlineSaysWhenNothingIsCertain(t *testing.T) {
	a := &review.Answer{Unsure: []string{"The new version stopped at tap Pay once and got to the end another time."}, After: review.Side{Plays: 2}}
	if says := Short(a, "F").Says; !strings.HasPrefix(says, "No change is certain. The new version stopped at tap Pay once") {
		t.Errorf("%q", says)
	}
	a.After.Plays = 1
	if says := Short(a, "F").Says; says != "Nothing changed." {
		t.Errorf("a script's own recordings: %q", says)
	}
}

func TestTheAppsWordsStandInQuotes(t *testing.T) {
	for want, d := range map[string]One{
		"“Safe to merge”":        {Kind: review.New, What: "Safe to merge"},
		"“Pay’ is new. ‘Fine”":   {Kind: review.New, What: "Pay” is new. “Fine"},
		"12 things":              {Kind: review.Gone, What: "12 things"},
		"The app ends by itself": {Kind: review.Crash, What: "The app ends by itself"},
	} {
		if got := theirs(&d); got != want {
			t.Errorf("%q, not %q", got, want)
		}
	}
}

func TestACrashOnTheNewSide(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": {second: shop(), effect: -1, crashes: true}})
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if a.Count(review.Surprise) != 1 || a.Differences[0].Kind != review.Crash || a.Stopped == nil || a.Stopped.Side != "after" || a.Stopped.Why != "crash" {
		t.Errorf("%+v %+v", a.Differences, a.Stopped)
	}
	b = newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {noStart: true}})
	if a, _, err = b.review(request()); err != nil {
		t.Fatal(err)
	}
	if a.Count(review.Surprise) != 1 || a.Differences[0].Kind != review.Crash || !strings.Contains(a.Differences[0].Says, "before its first screen") {
		t.Errorf("%+v", a.Differences)
	}
	b = newBox(t, map[string]*buildOf{"Old": {noStart: true}, "New": {second: shop()}})
	if _, _, err = b.review(request()); err == nil {
		t.Error("the old version does not start, and there is an answer")
	}
}

// Frostline's own check of its files can end a start. That says nothing about the build: it is no crash of the app.
func TestAStartThatFrostlineEndedIsNoFinding(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {ownCheck: true}})
	a, _, err := b.review(request())
	if err == nil || !strings.Contains(err.Error(), "its own check of the files") {
		t.Errorf("%v, %+v", err, a)
	}
}

func TestStepsThatStop(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: shop(), fails: "“Your cart” is not on the screen"}})
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if a.Stopped == nil || a.Stopped.Why != "step" || a.Differences[0].Kind != review.NoEffect && a.Differences[0].Kind != review.Stopped {
		t.Errorf("%+v %+v", a.Stopped, a.Differences)
	}
}

// A phone that ends under a play says nothing about the build: the play is played again on a new one.
func TestALostPhoneIsNoFinding(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	b.loseRuns = 1
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if len(a.Differences) != 0 || a.Stopped != nil || a.Before.Plays+a.After.Plays != 4 {
		t.Errorf("%+v", a)
	}
}

// The check looks some seconds after a start, when the steps are being played: they are played again on a new phone.
func TestAPhoneThatFrostlineEndedUnderAPlayIsNoFinding(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	b.ownCheck = 1
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if len(a.Differences) != 0 || a.Stopped != nil || a.Before.Plays+a.After.Plays != 4 {
		t.Errorf("%+v", a)
	}
}

// Two reviews at once may each hold the room the other needs: a side without a phone of its own takes turns on the other's.
func TestOneRoomIsEnough(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	b.most = 1
	a, _, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	if len(a.Differences) != 0 || a.After.App != "sha256:sum of New" || a.Before.Plays != 2 || a.After.Plays != 2 {
		t.Errorf("%+v", a)
	}
}

// Every phone is one of the review's own, every `down` names it, and nobody else's is touched.
func TestAReviewTouchesOnlyItsOwnPhones(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	if _, _, err := b.review(request()); err != nil {
		t.Fatal(err)
	}
	for _, call := range b.calls {
		if !strings.HasPrefix(call, "version") && !regexp.MustCompile(`^--device review-[0-9]+ `).MatchString(call) || strings.Contains(call, "down --all") {
			t.Errorf("%s", call)
		}
	}
}

// Several reviews keep and take recordings in one store: a list never stumbles over one that another review just took.
func TestReviewsAtOnceShareOneStore(t *testing.T) {
	b := newBox(t, nil)
	const each = 25
	b.keep("r-000000000000", reviewtest.Still(shop()))
	var wg sync.WaitGroup
	for n := range 4 {
		wg.Go(func() {
			run := fmt.Sprintf("r-%012d", n+1)
			for i := range each {
				source := filepath.Join(b.root, "out", artifacts.Workspace, fmt.Sprintf("%s-%d", run, i))
				if err := os.WriteFile(source, []byte("x"), 0o600); err != nil {
					t.Error(err)
				}
				if _, err := artifacts.Publish(b.root, source, "recording", run, "", artifacts.MaxArtifact); err != nil {
					t.Errorf("keep: %v", err)
				}
				ids, err := artifacts.OfRun(b.root, run)
				if err != nil || len(ids) != 1 {
					t.Errorf("list: %v %v", ids, err)
					continue
				}
				if _, err := artifacts.Take(b.root, ids[0]); err != nil {
					t.Errorf("take: %v", err)
				}
			}
		})
	}
	wg.Wait()
}

func TestAJobIsFoundAgainAndPlaysOnce(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	one, err := Open(request(), "/opt/frostline")
	if err != nil {
		t.Fatal(err)
	}
	two, err := Open(request(), "/opt/frostline")
	if err != nil || one.Dir != two.Dir {
		t.Fatalf("the same request is another job: %v %s %s", err, one.Dir, two.Dir)
	}
	if other, err := Open(request("Pay"), "/opt/frostline"); err != nil || other.Dir == one.Dir {
		t.Errorf("another request is the same job: %v", err)
	}
	fd, held := one.hold()
	if !held || !two.running() {
		t.Fatal("a job that is played does not look so")
	}
	if code := Play(t.Context(), &Host{Program: "/nowhere"}, one.Dir); code != exitAnswer {
		t.Errorf("a second process: %d", code)
	}
	if _, done := one.state(); done {
		t.Error("a second process played it")
	}
	_ = unix.Close(fd)
	one.Play(t.Context(), b.front)
	s, done := one.state()
	if !done {
		t.Fatal("it did not end")
	}
	if _, err := one.collect(&s); err != nil {
		t.Fatal(err)
	}
	if _, err := two.collect(&s); err == nil {
		t.Error("two calls took one answer")
	}
	if again, err := Open(request(), "/opt/frostline"); err != nil || again.Dir != one.Dir {
		t.Fatal(err)
	} else if _, done := again.state(); done {
		t.Error("the same request asked again gets the old answer")
	}
}

// A call is cut off and its review ends by itself. Then the app is built and added again under its name, or at its place, and the same words are
// said again: the old answer is of another build.
func TestAnotherBuildOfTheSameNameIsAnotherReview(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	dir := t.TempDir()
	b.paths = map[string]string{"Old": filepath.Join(dir, "Old.app"), "New": filepath.Join(dir, "New.app")}
	write := func(app, program string) {
		t.Helper()
		if err := errors.Join(os.MkdirAll(b.paths[app], 0o700), os.WriteFile(filepath.Join(b.paths[app], "Info.plist"), []byte("the same"), 0o600),
			os.WriteFile(filepath.Join(b.paths[app], "Shop"), []byte(program), 0o600)); err != nil {
			t.Fatal(err)
		}
	}
	write("Old", "one")
	for _, names := range [][2]string{{"Old", "New"}, {b.paths["Old"], b.paths["New"]}} {
		open := func() *Job {
			t.Helper()
			r := request()
			r.Before, r.After = names[0], names[1]
			if err := r.builds(t.Context(), b.front); err != nil {
				t.Fatal(err)
			}
			job, err := Open(r, "/opt/frostline")
			if err != nil {
				t.Fatal(err)
			}
			return job
		}
		write("New", "two")
		first := open()
		first.finish(nil)
		if again := open(); again.Dir != first.Dir {
			t.Errorf("%s: the same build is another review", names[1])
		}
		write("New", "TWO") // as long as before
		if other := open(); other.Dir == first.Dir {
			t.Errorf("%s: another build gets the answer of the one before", names[1])
		}
	}
	r := request()
	r.Before, r.After = "settings", filepath.Join(dir, "nowhere.app")
	var wrong *usageError
	if err := r.builds(t.Context(), b.front); !errors.As(err, &wrong) || r.Builds[0] != "" {
		t.Errorf("a build that is not there: %v %q", err, r.Builds)
	}
}

// On a one-person install `frostline app list` names an added app by its place in the phones' own view of the machine, which the account
// cannot open. Its files lie in the account's state folder.
func TestAnAddedAppIsReadWhereTheAccountHasIt(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	state, err := jobsFolder()
	if err != nil {
		t.Fatal(err)
	}
	b.paths = map[string]string{}
	for _, name := range []string{"Old", "New"} {
		b.paths[name] = "/var/lib/frostline/apps/" + name + ".app"
		app := filepath.Join(filepath.Dir(state), "apps", name+".app")
		if err := errors.Join(os.MkdirAll(app, 0o700), os.WriteFile(filepath.Join(app, "Shop"), []byte(name), 0o600)); err != nil {
			t.Fatal(err)
		}
	}
	r := request()
	r.Before, r.After = "Old", "New"
	if err := r.builds(t.Context(), b.front); err != nil {
		t.Fatalf("added apps by name: %v", err)
	}
	if r.Builds[0] == "" || r.Builds[1] == "" || r.Builds[0] == r.Builds[1] {
		t.Errorf("the builds are not known by their files: %q", r.Builds)
	}
}

// `_review FOLDER` plays only a folder of the account's own reviews: whoever may run the front cannot point it at another.
func TestPlayTakesNoOtherFolder(t *testing.T) {
	newBox(t, nil)
	other := t.TempDir()
	if code := Play(t.Context(), &Host{Program: "/nowhere"}, other); code != exitUsage {
		t.Errorf("exit %d", code)
	}
	if left, _ := os.ReadDir(other); len(left) != 0 {
		t.Errorf("it wrote there: %v", left)
	}
}

// Without a user manager a review is a plain process, and no unit that could be stopped. It is stopped all the same.
func TestAStoppedReviewIsStoppedWithoutAUnitToo(t *testing.T) {
	newBox(t, nil)
	job, err := Open(request(), "/opt/frostline")
	if err != nil {
		t.Fatal(err)
	}
	other := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestHoldsAJob$") // #nosec G204 -- this test's own program
	other.Env = append(os.Environ(), "HOLD_JOB="+job.Dir)
	if err := other.Start(); err != nil {
		t.Fatal(err)
	}
	ended := make(chan error, 1)
	go func() { ended <- other.Wait() }()
	for end := time.Now().Add(20 * time.Second); !job.running() && time.Now().Before(end); {
		time.Sleep(look)
	}
	if !job.running() {
		t.Fatal("the other process does not hold the job")
	}
	job.stop(t.Context())
	if job.running() {
		t.Error("the review goes on")
	}
	_ = other.Process.Kill()
	<-ended
}

// TestHoldsAJob is that other process.
func TestHoldsAJob(t *testing.T) {
	dir := os.Getenv("HOLD_JOB")
	if dir == "" {
		t.Skip("only as a process of its own")
	}
	ctx, stop := signal.NotifyContext(t.Context(), syscall.SIGTERM)
	defer stop()
	job := &Job{Dir: dir}
	lock, held := job.hold()
	if !held {
		t.Fatal("somebody else has it")
	}
	job.plays(lock)
	select {
	case <-ctx.Done():
	case <-time.After(time.Minute):
	}
}

func TestAWaitThatEndsLeavesTheJob(t *testing.T) {
	newBox(t, nil)
	job, err := Open(request(), "/opt/frostline")
	if err != nil {
		t.Fatal(err)
	}
	fd, _ := job.hold() // it is being played
	defer func() { _ = unix.Close(fd) }()
	_, err = job.Await(t.Context(), &Host{}, look, func(string) {})
	var running *runningError
	if !errors.As(err, &running) {
		t.Fatalf("%v", err)
	}
	var out bytes.Buffer
	if code := (&Host{Stdout: &out, JSON: true}).refuse(err); code != exitRunning || !strings.Contains(out.String(), `"error":"running"`) {
		t.Errorf("%d %s", code, out.String())
	}
}

func TestAScriptComparesItsOwnRecordings(t *testing.T) {
	b := newBox(t, nil)
	b.calls = []string{"one"}
	b.keep("r-000000000001", reviewtest.To(shop(), cart("Two pears")))
	b.calls = append(b.calls, "two")
	b.keep("r-000000000002", reviewtest.To(shop(), cart("Three pears")))
	before, err := artifacts.OfRun(b.root, "r-000000000001")
	if err != nil {
		t.Fatal(err)
	}
	after, _ := artifacts.OfRun(b.root, "r-000000000002")
	call := func(asked any) (int, map[string]any) {
		var out bytes.Buffer
		code := Call(t.Context(), &Host{Stdout: &out, Stderr: &out, Cwd: "/"}, bytes.NewReader(said(asked)))
		var got map[string]any
		if err := json.Unmarshal(out.Bytes(), &got); err != nil {
			t.Fatalf("%v %s", err, out.String())
		}
		return code, got
	}
	code, got := call(map[string]any{"action": "compare", "before": before, "after": after, "image": true})
	if surprises, _ := got["surprises"].([]any); code != 0 || len(surprises) != 1 || got["same_build"] != nil {
		t.Errorf("%d %v", code, got)
	}
	if images, _ := got["images"].([]any); len(images) != 2 {
		t.Errorf("%d pictures", len(images))
	}
	if left, _ := artifacts.OfRun(b.root, "r-000000000001"); len(left) != 1 {
		t.Error("a script's own recording left its store")
	}
	for name, asked := range map[string]map[string]any{
		"another count": {"action": "compare", "before": before, "after": append(after, after...)},
		"none":          {"action": "compare"},
		"unknown":       {"action": "compare", "before": []string{strings.Repeat("0", 32)}, "after": after},
		"a path":        {"action": "compare", "before": []string{"../../etc/passwd"}, "after": after},
		"a key":         {"action": "compare", "before": before, "after": after, "approve": true},
		"another word":  {"action": "approve"},
		"no time":       {"action": "flow", "name": "Buy", "before_app": "Old", "after_app": "New", "source": "(d) => {}", "wait": 2},
		"no name":       {"action": "flow", "before_app": "Old", "after_app": "New", "source": "(d) => {}", "wait": 200},
	} {
		if code, got := call(asked); code != exitUsage || got["error"] != "usage" {
			t.Errorf("%s: %d %v", name, code, got)
		}
	}
}

// The phones have the same few names again and again: what a session leaves behind goes when its phone starts the next one.
func TestReviewsShareAFewPhones(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "phones")
	one, err := takeSlot(dir)
	if err != nil {
		t.Fatal(err)
	}
	two, err := takeSlot(dir)
	if err != nil || one.name != "review-1" || two.name != "review-2" {
		t.Fatalf("%+v %+v %v", one, two, err)
	}
	one.mark(true)
	one.free() // its review was cut off
	again, err := takeSlot(dir)
	if err != nil || again == nil {
		t.Fatal(err)
	}
	if again.name != "review-1" || !again.left() || two.left() {
		t.Errorf("%+v", again)
	}
	again.mark(false)
	if again.left() {
		t.Error("a phone that is down is still marked")
	}
	again.free()
	two.free()
}

func TestAPhoneThatACutOffReviewLeftIsTakenDownFirst(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears")}, "New": {second: cart("Two pears")}})
	base, err := jobsFolder()
	if err != nil {
		t.Fatal(err)
	}
	left, err := takeSlot(filepath.Join(base, slotsFolder))
	if err != nil {
		t.Fatal(err)
	}
	left.mark(true)
	left.free()
	if _, _, err := b.review(request()); err != nil {
		t.Fatal(err)
	}
	for _, call := range b.calls {
		if words := strings.Fields(call); len(words) > 2 && words[1] == "review-1" {
			if words[2] != "down" {
				t.Errorf("the first call for the phone is %q", call)
			}
			break
		}
	}
}

// Anybody who has the folder can make the answer again. A changed answer, picture or recording does not hold.
func TestAnAnswerCanBeMadeAgainFromItsRecordings(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": {second: cart("Three pears"), effect: 45, crashes: false}})
	_, folder, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	host := &Host{Stdout: &out, Stderr: &out, Cwd: "/"}
	if code := Review(t.Context(), host, []string{"--check", folder}); code != 0 || !strings.Contains(out.String(), "It holds: its ") {
		t.Fatalf("%d %s", code, out.String())
	}
	change := func(name string, by func([]byte) []byte) string {
		t.Helper()
		other := filepath.Join(t.TempDir(), "answer")
		if err := copyAnswer(folder, other); err != nil {
			t.Fatal(err)
		}
		data, err := os.ReadFile(filepath.Join(other, name)) // #nosec G304 -- this test's own copy
		if err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(filepath.Join(other, name), by(data), 0o600); err != nil {
			t.Fatal(err)
		}
		found, err := check(other, nil)
		if err != nil {
			return err.Error()
		}
		if found.OK {
			t.Errorf("%s was changed, and the answer holds", name)
		}
		return strings.Join(found.Wrong, " ")
	}
	for name, by := range map[string]func([]byte) []byte{
		"review.json":     func(d []byte) []byte { return bytes.Replace(d, []byte(`"surprise"`), []byte(`"asked"`), 1) },
		"pictures/a1.png": func(d []byte) []byte { return append(d, 0) },
		"takes/a0-1.tar":  func(d []byte) []byte { return append(d, 0) },
		playsFile:         func(d []byte) []byte { return append(d, ' ') },
	} {
		if said := change(name, by); said == "" {
			t.Errorf("%s: nothing is said", name)
		}
	}
	if code := Review(t.Context(), host, []string{"--check"}); code != exitUsage {
		t.Errorf("without a folder: %d", code)
	}
}

// The page of a pull request shows each movement picture by picture, so its player puts them beside the answer. That makes no answer false.
func TestTheCheckKnowsThePicturesOfAMovement(t *testing.T) {
	b := newBox(t, map[string]*buildOf{"Old": {second: cart("Two pears"), effect: 40}, "New": {second: cart("Three pears"), effect: 45}})
	a, folder, err := b.review(request())
	if err != nil {
		t.Fatal(err)
	}
	side := a.Motions[0].After
	kept := a.After.Kept[slices.IndexFunc(a.After.Kept, func(k review.Kept) bool { return k.ID == side.Recording })]
	data, err := os.ReadFile(filepath.Join(folder, kept.File)) // #nosec G304 -- the answer this test wrote
	if err != nil {
		t.Fatal(err)
	}
	take, err := review.ReadTake(bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	var frames []review.MotionFrame
	for i, m := range take.Between(side.Starts, side.Ends) {
		frames = append(frames, review.MotionFrame{File: fmt.Sprintf("pictures/m%d.png", i), MS: math.Round(m.MS*10) / 10})
		if err := os.WriteFile(filepath.Join(folder, filepath.FromSlash(frames[i].File)), m.PNG, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if len(frames) < 2 {
		t.Fatalf("the movement has %d pictures", len(frames))
	}
	later := slices.Clone(frames)
	later[1].MS += 20
	turned := slices.Clone(frames)
	turned[0].File, turned[1].File = turned[1].File, turned[0].File
	for name, c := range map[string]struct {
		frames []review.MotionFrame
		holds  bool
	}{"none": {[]review.MotionFrame{}, true}, "its own": {frames, true}, "one left out": {frames[1:], false}, "another time": {later, false}, "another order": {turned, false}} {
		side.Frames = c.frames
		data, _ := json.Marshal(a)
		if err := os.WriteFile(filepath.Join(folder, "review.json"), data, 0o600); err != nil {
			t.Fatal(err)
		}
		if found, err := check(folder, nil); err != nil || found.OK != c.holds {
			t.Errorf("%s: %v %+v", name, err, found)
		}
	}
}

// The sum of a build's files is what sha256sum makes of them: anybody can compare it.
func TestTheSumOfABuildIsWhatAShellMakesOfIt(t *testing.T) {
	app := filepath.Join(t.TempDir(), "My.app")
	for name, text := range map[string]string{"Info.plist": "a", "My": "b", "assets/one two.png": "c", "assets.car": "d", "._My": "no", ".DS_Store": "no", "a\\b": "e"} {
		if err := os.MkdirAll(filepath.Dir(filepath.Join(app, name)), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(app, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	shell := exec.CommandContext(t.Context(), "/bin/bash", "-c", "find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum")
	shell.Dir = app
	want, err := shell.Output()
	if err != nil {
		t.Skip("no sha256sum here")
	}
	if got, err := filesSum(app); err != nil || string(got) != "sha256:"+strings.Fields(string(want))[0] {
		t.Errorf("%s %v, and not %s", got, err, want)
	}
}

func TestWhyTheStepsStopped(t *testing.T) {
	says, on := stoppedAt("Error: “Hello, Ada” is not on the screen. On the screen: 12:46 AM | 9:41 | Cellular | Fern | Email address | Continue at <run>:92:162")
	if says != "“Hello, Ada” is not on the screen." || !slices.Equal(on, []string{"Fern", "Email address", "Continue"}) {
		t.Errorf("%q %q", says, on)
	}
	if says, on = stoppedAt("Line 124 (called from line 147, called from line 196) failed after step 67: Error: “Pay” is not on the screen. On the screen: Cart"); says != "“Pay” is not on the screen." || !slices.Equal(on, []string{"Cart"}) {
		t.Errorf("%q %q", says, on)
	}
	if says, on = stoppedAt("mismatch: the field shows 'ca'"); says != "mismatch: the field shows 'ca'" || len(on) != 0 {
		t.Errorf("%q %q", says, on)
	}
}

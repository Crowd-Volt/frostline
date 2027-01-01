package suite

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/internal/sampler"
)

// TestOptions is one split run of a test bundle: `test xctest PRODUCTS --devices N` and `--shard I/N`.
type TestOptions struct {
	Name     string   // the run's name; each part has it with a number behind it
	Output   string   // where junit.xml, summary.json, summary.txt and the folder of each part go
	JUnit    string   // --junit: the JUnit file goes there too
	Command  []string // the call as it was made, without the words of the split
	Shard    int      // from 0
	Shards   int      // 1 when the suite is not split over machines
	Devices  int
	Coverage bool // --enable-code-coverage
}

// TestRow is one test's result.
type TestRow struct {
	Seconds    *float64 `json:"seconds"`
	Class      string   `json:"class"`
	Name       string   `json:"name"`
	Result     string   `json:"result"` // passed, failed, skipped, crashed, expected_failure, flaky, or no-result: it was to run and nothing says it did
	Stop       string   `json:"stop,omitempty"`
	FailedStep string   `json:"failed_step,omitempty"`
	Framework  string   `json:"framework,omitempty"`
	Iteration  string   `json:"iteration,omitempty"`
	Device     string   `json:"device,omitempty"`
	Picture    string   `json:"picture,omitempty"`  // of the screen when a UI test failed: a file, from the results folder on
	Elements   string   `json:"elements,omitempty"` // and the list of what was on it
	SkippedWhy string   `json:"skipped_why,omitempty"`
	Failures   []string `json:"failures,omitempty"`
	Tries      []Try    `json:"tries,omitempty"` // every run of it, when it ran again (--retry-tests-on-failure): the result above is what they come to
	Part       int      `json:"part,omitempty"`
	KnownIssue int      `json:"known_issues,omitempty"`
}

// Try is one run of a test that ran more than once.
type Try struct {
	Seconds   *float64 `json:"seconds"`
	Result    string   `json:"result"`
	Iteration string   `json:"iteration,omitempty"`
	Failures  []string `json:"failures,omitempty"`
}

// ID is the test as the static list names it.
func (t *TestRow) ID() string { return key(t.Class) + "/" + t.Name }

// partSummary is what is read of the summary.json that the runner wrote for one part.
type partSummary struct {
	Target         string    `json:"target"`
	Mode           string    `json:"mode"`
	Note           string    `json:"note"`
	Tests          []TestRow `json:"tests"`
	SkippedClasses []string  `json:"skipped_classes"`
	Stops          []string  `json:"stops"`
	Iterations     int       `json:"iterations"`
	Finished       bool      `json:"finished"`
}

// PartRow is one part of the suite: one call of `test xctest` on one device.
type PartRow struct {
	sum        *partSummary
	Device     string   `json:"device"`
	Dir        string   `json:"test_dir,omitempty"`
	Error      string   `json:"error,omitempty"`   // why it has no results
	Message    string   `json:"message,omitempty"` // the call's own words
	Note       string   `json:"note,omitempty"`
	Stops      []string `json:"stops,omitempty"`
	Classes    []string `json:"classes"`
	Seconds    float64  `json:"seconds"`
	Start      float64  `json:"start_s"` // since the run began
	Part       int      `json:"part"`
	Try        int      `json:"try"`
	Tests      int      `json:"tests"` // how many have a result
	Relaunched int      `json:"relaunched,omitempty"`
	Exit       int      `json:"exit"`
	Rest       bool     `json:"rest,omitempty"` // it also ran what the static list cannot name
	Finished   bool     `json:"finished"`
	fatal      bool
}

// ShardOf says which part of the whole suite a run was.
type ShardOf struct {
	Plan  string `json:"plan"` // the same in every shard of one suite
	Index int    `json:"index"`
	Count int    `json:"count"`
}

// testRun is one split run while it goes on.
type testRun struct {
	start time.Time
	fatal *PartRow // a refusal that every part would meet: nothing more is started
	plan  *testPlan
	pool  *pool
	gate  *gate
	o     *TestOptions
	stop  context.CancelFunc
	rows  []PartRow // every try, in the order they ended
	final []*PartRow
	ups   []Up
	parts []part
	env   Env
	mu    sync.Mutex
}

const (
	codeRan   = exitPassed     // the part has results, all of them good
	codeRed   = exitStepFailed // the part has results, and not all are good
	partTries = 2
)

// runParts runs the parts of this machine on its devices, and returns when all are through.
func runParts(ctx context.Context, o *TestOptions, plan *testPlan, env Env) *testRun {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	r := &testRun{env: env, o: o, plan: plan, parts: plan.parts(o.Shard, o.Devices), pool: newPool(), start: env.Now(), stop: stop}
	r.pool.noun = "parts"
	r.final = make([]*PartRow, len(r.parts))
	for i := range r.parts {
		r.pool.queue = append(r.pool.queue, &work{i: i})
	}
	if len(r.parts) == 0 {
		return r
	}
	n := min(o.Devices, len(r.parts))
	r.pool.expect(n)
	r.gate = newGate(n, env)
	defer context.AfterFunc(ctx, r.pool.wake)()
	if n > 1 {
		go r.gate.learn(ctx, env)
	}
	r.ups = make([]Up, n)
	var wg sync.WaitGroup
	var starting sync.WaitGroup
	for i := range n {
		wg.Add(1)
		starting.Add(1)
		joined := sync.OnceFunc(starting.Done)
		go func() {
			defer wg.Done()
			defer joined()
			r.device(ctx, i, joined)
		}()
	}
	go func() { starting.Wait(); r.pool.allJoined() }()
	wg.Wait()
	r.takeDown(ctx)
	return r
}

// device is one phone: it waits for its turn and for room as a device of a suite of flows does (gate), and then runs parts until none is
// left. The runner starts and ends the phone around each part, so there is no `up` of its own: the first part's call is what the gate and
// the box's admission see.
func (r *testRun) device(ctx context.Context, i int, joined func()) {
	defer r.gate.done(i)
	name := DevicePrefix + fmt.Sprint(i+1)
	up := &r.ups[i]
	up.Device = name
	answered := sync.OnceFunc(r.pool.answered)
	defer answered()
	if err := r.gate.wait(ctx, r.env, r.pool, i, up, answered); err != nil {
		up.Code, up.Error, up.Held = exitNoRoom, err.Error(), true
		return
	}
	r.pool.join(r.env, name)
	joined()
	answered()
	pause := r.env.UpPause
	if pause == 0 {
		pause = 15 * time.Second
	}
	again := sampler.Steps(sampler.Retry, pause)
	refusedSince := time.Time{}
	for {
		w, _ := r.pool.next(ctx, name)
		if w == nil {
			return
		}
		admitted := time.AfterFunc(r.gate.admitted, func() { r.gate.done(i) })
		row, last := r.try(ctx, name, w)
		admitted.Stop()
		r.gate.done(i)
		up.Tries++
		if row.Error != "" && (full(last) || busy(last)) && ctx.Err() == nil {
			// The box had no room for this phone now: the part goes back untried, and the others may take it.
			if refusedSince.IsZero() {
				refusedSince = r.env.Now()
			}
			limit := r.env.RoomWait
			if limit == 0 {
				limit = 5 * time.Minute
			}
			if r.env.Now().Sub(refusedSince) < limit {
				_ = os.RemoveAll(row.Dir) // nothing of the part ran: the next one to ask begins with an empty folder
				r.pool.giveBack(name, w)
				r.env.Say(fmt.Sprintf("%s: the box refused it (%s); asking again in %s", name, clip(row.Message, 200), pause))
				wanted, cancel := r.pool.whileFlowsWait(ctx)
				err := again.Wait(wanted)
				cancel()
				up.Waited = seconds(r.env.Now().Sub(refusedSince))
				if err != nil && ctx.Err() == nil { // the others took everything that was left
					up.Code, up.Error = exitNoRoom, row.Message
					return
				}
				r.pool.join(r.env, name)
				continue
			}
		}
		refusedSince = time.Time{}
		r.settle(ctx, name, w, row)
	}
}

// settle takes one try's result: it counts, or the part runs once more.
func (r *testRun) settle(ctx context.Context, device string, w *work, row *PartRow) {
	code := codeRan
	switch {
	case row.sum == nil:
		code = max(row.Exit, 1)
		if code == exitStepFailed || code == exitUsage {
			code = 1
		}
	case row.Exit != 0:
		code = codeRed
	}
	w.tries = append(w.tries, Attempt{Device: device, Code: code, Seconds: row.Seconds, Message: row.Message})
	retry := row.sum == nil && !row.fatal && ctx.Err() == nil && len(w.tries) < partTries
	r.mu.Lock()
	r.rows = append(r.rows, *row)
	if !retry {
		kept := *row
		r.final[w.i] = &kept
	}
	if row.fatal && r.fatal == nil {
		r.fatal = row
		r.stop()
	}
	r.mu.Unlock()
	switch {
	case retry:
		r.env.Say(fmt.Sprintf("REPEAT  part %d ended on %s without results (%s); its %d classes run once more, on another device if one is there",
			row.Part, device, clip(row.Message, 300), len(row.Classes)))
	case row.sum == nil:
		r.env.Say(fmt.Sprintf("part %d on %s has no results: %s", row.Part, device, clip(row.Message, 300)))
	default:
		r.env.Say(r.told(row))
	}
	r.pool.settle(r.env, device, w, false, retry)
}

// told is the line of a part that has results, and one for each test of it that is not good.
func (r *testRun) told(row *PartRow) string {
	counts := map[string]int{}
	var bad []string
	for i := range row.sum.Tests {
		t := &row.sum.Tests[i]
		counts[t.Result]++
		if t.Result == "failed" || t.Result == "crashed" {
			bad = append(bad, fmt.Sprintf("  %s %s %s", strings.ToUpper(t.Result), t.ID(), clip(strings.Join(t.Failures[:min(1, len(t.Failures))], ""), 200)))
		}
	}
	line := fmt.Sprintf("part %d of %d on %s: %d tests of %d classes in %.0f s, %d passed, %d failed", row.Part, len(r.parts), row.Device,
		len(row.sum.Tests), len(row.Classes), row.Seconds, counts["passed"]+counts["expected_failure"], counts["failed"])
	for _, k := range []string{"crashed", flaky, "skipped"} {
		if counts[k] != 0 {
			line += fmt.Sprintf(", %d %s", counts[k], k)
		}
	}
	return strings.Join(append([]string{line}, bad...), "\n")
}

// try runs one part on device.
func (r *testRun) try(ctx context.Context, device string, w *work) (*PartRow, []byte) {
	pt := &r.parts[w.i]
	row := &PartRow{Device: device, Part: w.i + 1, Try: len(w.tries) + 1, Rest: pt.loose, Classes: []string{}}
	for _, c := range pt.classes {
		row.Classes = append(row.Classes, r.plan.all[c].name)
	}
	name := fmt.Sprintf("%s-p%d", r.o.Name, row.Part)
	dir := filepath.Join(r.o.Output, "parts", fmt.Sprint(row.Part))
	if row.Try > 1 {
		dir = fmt.Sprintf("%s-try%d", dir, row.Try)
	}
	// A name is taken once, and also a call that the box refuses for want of room has taken it.
	if w.asks++; w.asks > 1 {
		name = fmt.Sprintf("%s-%d", name, w.asks)
	}
	t0 := r.env.Now()
	row.Start = seconds(t0.Sub(r.start))
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // the caller's own results folder
		row.Exit, row.Error, row.Message, row.fatal = 1, "output", err.Error(), true
		return row, nil
	}
	row.Dir = dir
	args := slices.Clone(r.o.Command)
	args = append(args, "--name", name, "--evidence-dir", dir)
	if pt.spec != "" {
		args = append(args, "--part", pt.spec)
	}
	code, last := callLogged(ctx, r.env, device, args, dir+".log")
	row.Exit, row.Seconds = code, seconds(r.env.Now().Sub(t0))
	var answer struct {
		Error string `json:"error"`
		OK    bool   `json:"ok"`
	}
	_ = json.Unmarshal(last, &answer)
	if row.Message = message(last); answer.OK {
		row.Message = ""
	}
	// Only a run that came to its end has results: a call that was cut short may leave a summary behind, and its answer says neither.
	if answer.OK && code == 0 || answer.Error == "test-failed" {
		row.sum = readPart(filepath.Join(dir, "summary.json"))
	}
	if row.sum == nil {
		row.Error = answer.Error
		if row.Error == "" {
			row.Error = "no-results"
		}
		if row.Message == "" {
			row.Message = fmt.Sprintf("the call ended with exit %d and left no summary", code)
		}
		row.fatal = code == exitUsage || answer.Error == "unsupported" // every other part would be refused as well
		return row, last
	}
	row.Tests, row.Finished, row.Stops, row.Note = len(row.sum.Tests), row.sum.Finished, row.sum.Stops, row.sum.Note
	row.Relaunched = max(0, row.sum.Iterations-1)
	return row, last
}

func readPart(file string) *partSummary {
	data, err := os.ReadFile(file) // #nosec G304 -- the folder this run named for the part
	if err != nil {
		return nil
	}
	var sum partSummary
	if json.Unmarshal(data, &sum) != nil {
		return nil
	}
	return &sum
}

// takeDown ends the phones of calls that did not end on their own: the runner ends its phone itself, unless it was cut off.
func (r *testRun) takeDown(ctx context.Context) {
	left := map[string]bool{}
	for i := range r.rows {
		left[r.rows[i].Device] = r.rows[i].sum == nil
	}
	if ctx.Err() != nil {
		for _, up := range r.ups {
			left[up.Device] = left[up.Device] || up.Tries != 0
		}
	}
	downCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Minute)
	defer cancel()
	var wg sync.WaitGroup
	for device, yes := range left {
		if yes && device != "" {
			wg.Add(1)
			go func() { defer wg.Done(); r.env.Call(downCtx, device, []string{"down"}, io.Discard) }()
		}
	}
	wg.Wait()
}

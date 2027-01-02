//go:build linux

package reviewflow

import (
	"bytes"
	"context"
	"crypto/rand"
	_ "embed" // the wrapper is a file of its own, read as JavaScript
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"frostline/codemode/artifacts"
	"frostline/domain/nextstep"
	"frostline/review"
)

//go:embed wrapper.js
var wrapper string

//go:embed flow.js
var flowHelpers string

const (
	// A stepped tap takes 5 to 20 seconds, and more than 30 for a long push on a very busy computer. A recording that runs out of time is
	// not used. A longer limit costs nothing: Frostline reserves the same room for any length.
	steppedSeconds = 90
	normalSeconds  = 40
	playSeconds    = 420
	// The run's whole answer has answerBytes, the most there is. What ran has ranBytes of it, so that how the play went always fits.
	answerBytes = 20000
	ranBytes    = 11000
	maxReply    = 8 << 20
)

// Front runs one Frostline command as the caller and answers its last line, its exit code, and an error only when it could not run.
type Front func(ctx context.Context, stdin string, argv ...string) ([]byte, int, error)

// Exec is Front by the program at path, with the environment of a job.
func Exec(path string, environ []string) Front {
	return func(ctx context.Context, stdin string, argv ...string) ([]byte, int, error) {
		cmd := exec.CommandContext(ctx, path, argv...) // #nosec G204 -- the front itself, with words this package wrote
		cmd.Env = append(slices.DeleteFunc(slices.Clone(environ), func(e string) bool {
			return strings.HasPrefix(e, "FROSTLINE_DEVICE=") || strings.HasPrefix(e, "FROSTLINE_OUTPUT=") || strings.HasPrefix(e, "FROSTLINE_WARM_POOL=")
		}), "FROSTLINE_OUTPUT=json", "FROSTLINE_WARM_POOL=0") // no phone in reserve: a review has its own and leaves none behind
		cmd.Stdin = strings.NewReader(stdin)
		var out, said bounded
		cmd.Stdout, cmd.Stderr = &out, &said
		// A phone stopped in the middle of a recording keeps that recording's room for good: the script ends first, by itself.
		cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) }
		cmd.WaitDelay = 20 * time.Second
		err := cmd.Run()
		var exit *exec.ExitError
		if err != nil && !errors.As(err, &exit) {
			return nil, 1, fmt.Errorf("run frostline: %w", err)
		}
		lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
		last := lines[len(lines)-1]
		if !json.Valid(last) {
			last = lastJSON(said.Bytes())
		}
		return last, cmd.ProcessState.ExitCode(), nil
	}
}

func lastJSON(text []byte) []byte {
	lines := bytes.Split(bytes.TrimSpace(text), []byte("\n"))
	for _, line := range slices.Backward(lines) {
		if bytes.HasPrefix(line, []byte("{")) && json.Valid(line) {
			return line
		}
	}
	return nil
}

type bounded struct{ bytes.Buffer }

func (b *bounded) Write(p []byte) (int, error) {
	if room := maxReply - b.Len(); room > 0 {
		b.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

// failedError is a command of Frostline that said no.
type failedError struct {
	doing, code, message string
	why                  string
	next                 nextstep.Step
}

func (e *failedError) Error() string { return e.doing + ": " + e.message }

// noRoom is whether Frostline had no room for a recording or a phone right now: others on this account count too.
func noRoom(err error) bool {
	var failed *failedError
	return errors.As(err, &failed) && failed != nil && (strings.Contains(failed.message, "no room") || strings.Contains(failed.message, "more than its") || failed.code == "full")
}

type reply struct {
	OK      *bool  `json:"ok"`
	Message string `json:"message"`
	Why     string `json:"why"`
	nextstep.Said
	Error json.RawMessage `json:"error"`
}

func (r *reply) code() string {
	var code string
	_ = json.Unmarshal(r.Error, &code)
	return code
}

// ask runs a command and decodes its answer into out.
func ask(ctx context.Context, front Front, doing string, out any, stdin string, argv ...string) error {
	last, code, err := front(ctx, stdin, append(argv, "--json")...)
	if err != nil {
		return err
	}
	var r reply
	if json.Unmarshal(last, &r) != nil {
		return &failedError{doing: doing, message: "Frostline gave no answer (exit " + strconv.Itoa(code) + ")"}
	}
	if code != 0 || r.OK != nil && !*r.OK {
		return &failedError{doing: doing, code: r.code(), why: r.Why, message: review.Plain(r.Message, 600), next: r.Step()}
	}
	if out != nil && json.Unmarshal(last, out) != nil {
		return &failedError{doing: doing, message: "Frostline's answer could not be read"}
	}
	return nil
}

// App is a build as the phone runs it.
type App struct {
	Sum    string `json:"receipt_sha256"` // of the build as Frostline took it in, with its name
	Files  string `json:"signature"`      // of its files alone; an older Frostline does not say it
	Bundle string `json:"bundle_id"`
	Source string `json:"source"`
}

// status is the part of `frostline status` a review reads.
type status struct {
	Alive *bool  `json:"app_alive"`
	App   App    `json:"app"`
	State string `json:"state"`
	Exit  struct {
		Reason   string `json:"abort_reason"`
		Signal   string `json:"exit_signal"`
		KilledBy string `json:"killed_by"` // not by itself: the phone's own watchdog did it, or Frostline's own check of its files
	} `json:"app_exit"`
	Type struct {
		Name   string     `json:"name"`
		Points [2]float64 `json:"points"`
	} `json:"device_type"`
}

// lostError is a phone that ended under a play. It says nothing about the build: the same steps are played again on a new phone.
type lostError struct{ step string }

func (e *lostError) Error() string { return "Playing the steps: the phone ended " + e.step }

// lost is whether the phone itself is gone, and not only the app on it.
func (s *status) lost() bool {
	return s.State == "ended" || s.State == "failed" || s.Exit.KilledBy != ""
}

// phone is the one phone a review plays on. It is the review's own: nobody else's phone is touched.
type phone struct {
	since time.Time // when the app was last started: what the log says of earlier is of another play
	front Front
	slot  *slot
	store func() (string, error) // where this account's scripts keep recordings
	log   func(format string, args ...any)
	name  string
	app   string // the build that is on it now, as it was given
	look  string // the round it is set to
	turn  sync.Mutex
	held  atomic.Bool // it is up, or may be
}

// endsAtStartError is a build whose app ended before its first screen, twice.
type endsAtStartError struct{ says string }

func (e *endsAtStartError) Error() string { return "Starting the app: " + e.says }

// endedAtStart is that as a play: nothing was seen of this side.
func endedAtStart(e *endsAtStartError) *played {
	return &played{Played: &review.Played{Troubles: []review.Trouble{{Kind: review.Crash, Says: "The app ended by itself before its first screen. " + e.says}},
		Stopped: &review.Stop{Step: "the start", Why: "crash", Says: "The app ended by itself before its first screen.", OnScreen: []string{}}}}
}

func (p *phone) say(ctx context.Context, doing string, out any, argv ...string) error {
	return ask(ctx, p.front, doing, out, "", append([]string{"--device", p.name}, argv...)...)
}

// start opens app fresh, as after an install, in the look of round. A phone that will not do it is given back, and a new one tries it
// once more: now and then an app ends at its start for a reason of the machine and not of its own.
func (p *phone) start(ctx context.Context, app, round string) (*status, error) {
	err := p.open(ctx, app, round)
	var failed *failedError
	if errors.As(err, &failed) && !noRoom(err) && ctx.Err() == nil {
		p.log("%v. Trying once more.", err)
		p.stop(ctx)
		err = p.open(ctx, app, round)
	}
	// a start that Frostline's own check of its files ended says nothing of the build
	if errors.As(err, &failed) && failed.code == "launch-failed" && failed.why != "own-check" && strings.Contains(failed.message, "exited") {
		return nil, &endsAtStartError{says: failed.message}
	}
	if err != nil {
		return nil, err
	}
	var s status
	return &s, p.say(ctx, "Reading the phone", &s, "status")
}

func (p *phone) open(ctx context.Context, app, round string) error {
	p.since = time.Now()
	if !p.held.Load() {
		argv := []string{"up"}
		if strings.Contains(app, "/") {
			argv = append(argv, "--app")
		}
		if p.slot.left() {
			p.held.Store(true)
			p.stop(ctx)
		}
		p.held.Store(true)
		p.slot.mark(true)
		p.look = ""
		if err := p.say(ctx, "Starting the phone", nil, append(argv, app, "--minutes", "55", "--dev", "--status-bar-941", "--clear-state", "--keychain", "--app-logs", "--variant", "set.reducemotion.off")...); err != nil {
			return err
		}
	} else {
		argv := []string{"relaunch", "--clear-state"}
		if app != p.app {
			argv = append(argv, "--app", app)
		}
		if err := p.set(ctx, round); err != nil {
			return err
		}
		if err := p.say(ctx, "Starting the app again", nil, argv...); err != nil {
			return err
		}
	}
	p.app = app
	return p.set(ctx, round)
}

// set turns the phone's look, dark or large text, and its connection.
func (p *phone) set(ctx context.Context, round string) error {
	if round == p.look {
		return nil
	}
	if err := p.say(ctx, "Turning dark mode", nil, "device", "appearance", map[bool]string{true: "dark", false: "light"}[round == review.Dark]); err != nil {
		return err
	}
	if err := p.say(ctx, "Turning the text size", nil, "device", "accessibility", "--text-size", map[bool]string{true: "accessibility-large", false: "large"}[round == review.LargeText]); err != nil {
		return err
	}
	if slow := round == review.Slow; slow || p.look == review.Slow {
		if err := p.say(ctx, "Turning the connection", nil, "device", "conditions", map[bool]string{true: "3G", false: "off"}[slow]); err != nil {
			return err
		}
	}
	p.look = round
	return nil
}

// stop gives the phone back. It is called on every way out.
func (p *phone) stop(ctx context.Context) {
	if !p.held.Swap(false) {
		return
	}
	still, cancel := context.WithTimeout(context.WithoutCancel(ctx), 60*time.Second)
	defer cancel()
	// What the apps saved on it is of no use to anybody, and it is 170 MB each.
	if err := p.say(still, "Stopping the phone", nil, "down"); err != nil {
		p.log("%v", err)
	}
	if err := p.say(still, "Clearing the phone's data", nil, "state", "clear", "--all"); err != nil {
		p.log("%v", err)
	}
	p.slot.mark(false)
}

// point is where a tap landed; null for one that is not played frame by frame.
type point *[2]float64

type told struct {
	At       []json.RawMessage `json:"at"`
	Did      []review.Input    `json:"did"`
	Effect   []float64         `json:"effect"`
	Plain    []int             `json:"plain"` // the inputs that were to go frame by frame and did not
	Troubles []review.Trouble  `json:"troubles"`
	Ran      []string          `json:"ran"`   // the names of what the app says ran, before the first input and after each, each where it was heard first
	Began    []int64           `json:"began"` // when each input began, in ms
	Short    bool              `json:"short"`
}

// points are where the taps landed, for a play frame by frame.
func (t *told) points() []point {
	out := make([]point, len(t.At))
	for i, raw := range t.At {
		var p [2]float64
		if string(raw) != "null" && json.Unmarshal(raw, &p) == nil {
			out[i] = &p
		}
	}
	return out
}

const (
	ranLine  = "frostline-ran: "
	ranTime  = "2006-01-02 15:04:05.000000-0700" // how a line of the system's log begins
	ranLines = 20000
	notAll   = "..." // the name that says that there were more
)

// logged is the app's own log: the lines that say what ran.
type logged struct {
	Lines     []string `json:"lines"`
	Truncated bool     `json:"truncated"`
}

// ran is what the app says ran, each name once, by the input it was heard after first, without what no name can be: its words go into an answer.
func (t *told) ran(log *logged, since time.Time) [][]string {
	out := make([][]string, len(t.Did)+1)
	for i := range out {
		out[i] = []string{}
	}
	heard := map[string]bool{}
	hear := func(at int, names string) {
		for _, name := range strings.Fields(names) {
			if name = review.Plain(name, 80); name != "" && !heard[name] {
				heard[name], out[at] = true, append(out[at], name)
			}
		}
	}
	for i, names := range t.Ran {
		if i < len(out) {
			hear(i, names)
		}
	}
	for _, line := range log.Lines {
		_, names, found := strings.Cut(line, ranLine)
		if !found || len(line) < len(ranTime) {
			continue
		}
		when, err := time.Parse(ranTime, line[:len(ranTime)])
		if err != nil || when.Before(since) {
			continue
		}
		at := 0
		for at < len(t.Began) && at < len(t.Did) && t.Began[at] <= when.UnixMilli() {
			at++
		}
		hear(at, names)
	}
	if len(heard) == 0 {
		return nil
	}
	if log.Truncated || len(log.Lines) >= ranLines {
		hear(0, notAll)
	}
	return out
}

// logged reads what the app wrote down since it was started. A script could not: it is given the last 64 KB of a log, and a page alone may write more.
func (p *phone) logged(ctx context.Context) *logged {
	var out logged
	if err := p.say(ctx, "Reading the app's log", &out, "logs", "--native", "--grep", ranLine, "--tail", strconv.Itoa(ranLines)); err != nil {
		p.log("%v. What ran is not known for this play.", err)
		return &logged{Truncated: true}
	}
	return &out
}

// plan is how the steps are played.
type plan struct {
	points []point // the taps that go frame by frame, by their number among the taps; nil: none
	until  int     // short: the play ends after this input
	short  bool
	other  bool // on the other version's phone, which has nothing to do then
}

// stepsAt says of each input whether it went frame by frame. The places are counted by tap, and the inputs hold everything else too.
func stepsAt(points []point, did []review.Input) []bool {
	if points == nil {
		return nil
	}
	out, tap := make([]bool, len(did)), 0
	for i, in := range did {
		if in.Verb == "tap" {
			out[i] = tap < len(points) && points[tap] != nil
			tap++
		}
	}
	return out
}

func hasPoint(list []point) bool {
	return slices.ContainsFunc(list, func(p point) bool { return p != nil })
}

// played is one play and the recordings of it, still in the account's store.
type played struct {
	*review.Played
	points []point
	log    string
	why    string // what Frostline said of the run, when it failed
	kept   []review.TakeID
	sums   []review.Sum
	files  [][]byte
}

func inputs() []string { return []string{"tap", "type", "swipe", "key", "gesture", "relaunch"} }
func deviceInputs() []string {
	return []string{"openUrl", "rotate", "appearance", "home", "foreground", "shake", "push", "lock", "unlock", "keyboard"}
}

// script is the steps with the wrapper around them, and the line its answer begins with.
func script(steps *Steps, size [2]float64, how plan) (text, mark string, line int) {
	var name [12]byte
	_, _ = rand.Read(name[:])
	secret := hex.EncodeToString(name[:])
	mark = "review " + secret
	seconds := normalSeconds
	if how.points != nil {
		seconds = steppedSeconds
	}
	list := func(v any) string { data, _ := json.Marshal(v); return string(data) }
	helpers, places, until := "", "null", "null"
	if steps.Flow {
		helpers = flowHelpers
	}
	if how.points != nil {
		places = list(placesOf(how.points))
	}
	if how.short {
		until = strconv.Itoa(how.until)
	}
	types := []string{"{{ANY}}", "", "{{DTYPE}}", "", "{{STYPE}}", ""}
	if steps.Typed {
		types = []string{"{{ANY}}", ": any", "{{DTYPE}}", ": FrostlineDevice", "{{STYPE}}", ": ((d: FrostlineDevice) => unknown)"}
	}
	text = strings.ReplaceAll(wrapper, "{{FLOW}}", helpers)
	text = strings.NewReplacer(append(types, "{{POINTS}}", places, "{{UNTIL}}", until, "{{SECONDS}}", strconv.Itoa(seconds), "{{INPUTS}}", list(inputs()), "{{DEVICE}}", list(deviceInputs()),
		"{{SIZE}}", list(size), "{{ROOM}}", strconv.Itoa(ranBytes), "{{MARK}}", mark)...).Replace(text)
	// The steps share a script with this wrapper. A name nobody can guess keeps the bare phone out of their reach.
	text = strings.ReplaceAll(text, "__phone", "__phone_"+secret[:12])
	if !steps.Typed {
		text = "// @ts-nocheck\n" + text
	}
	before, after, _ := strings.Cut(text, "{{STEPS}}")
	return before + steps.Body + after, mark, strings.Count(before, "\n") + 1
}

// placesOf are the places of the taps as one text, "201,550;;88,120": a TypeScript script may hold 512 opening brackets, and fourteen
// pairs in brackets took too many of them.
func placesOf(points []point) string {
	words := make([]string, len(points))
	for i, p := range points {
		if p != nil {
			words[i] = strconv.FormatFloat(p[0], 'f', -1, 64) + "," + strconv.FormatFloat(p[1], 'f', -1, 64)
		}
	}
	return strings.Join(words, ";")
}

type runReply struct {
	reply
	Run    string `json:"run_id"`
	Stdout string `json:"stdout"`
	Screen struct {
		Labels []json.RawMessage `json:"labels"`
	} `json:"screen"`
}

// play runs the steps once. A side that stops before the end is an answer; what went wrong with the review itself is an error.
func (p *phone) play(ctx context.Context, steps *Steps, size [2]float64, how plan) (*played, error) {
	text, mark, line := script(steps, size, how)
	last, code, err := p.front(ctx, text, "--device", p.name, "run", "-", "--lang", map[bool]string{true: "ts", false: "js"}[steps.Typed], "--timeout", strconv.Itoa(playSeconds), "--out-tokens", strconv.Itoa(answerBytes), "--json")
	if err != nil {
		return nil, err
	}
	var r runReply
	if json.Unmarshal(last, &r) != nil || r.OK == nil {
		return nil, &failedError{doing: "Playing the steps", message: "Frostline gave no answer (exit " + strconv.Itoa(code) + ")"}
	}
	if r.code() == "type" {
		return nil, mistake(steps, &r, line)
	}
	var t told
	said := false
	var log []string
	for l := range strings.SplitSeq(r.Stdout, "\n") {
		if rest, own := strings.CutPrefix(l, mark); own {
			said = json.Unmarshal([]byte(rest), &t) == nil
		} else if !strings.HasPrefix(l, "FrostlineError") && !strings.HasPrefix(strings.TrimSpace(l), "at ") {
			log = append(log, l)
		}
	}
	out := &played{Played: &review.Played{Inputs: t.Did, Effect: t.Effect, Troubles: t.Troubles, Ran: t.ran(p.logged(ctx), p.since), Short: t.Short, Stepped: how.points != nil, StepsAt: stepsAt(how.points, t.Did)}, points: t.points(),
		log: review.Plain(strings.Join(log, " / "), 2000)}
	for i, tap := 0, 0; i < len(out.Inputs) && tap < len(out.points); i++ {
		if out.Inputs[i].Verb == "tap" {
			out.Inputs[i].At = out.points[tap]
			tap++
		}
	}
	for _, i := range t.Plain {
		if i >= 0 && i < len(out.StepsAt) {
			out.StepsAt[i] = false
		}
	}
	if !*r.OK {
		out.why = review.Plain(r.Message, 400)
		says, onScreen := stoppedAt(r.Message)
		out.Stopped = &review.Stop{Step: "the start", Why: "step", Says: says, OnScreen: onScreen}
		if n := len(t.Did); n > 0 {
			out.Stopped.Step = review.Plain(t.Did[n-1].Verb+" "+t.Did[n-1].Target, 80)
		}
	}
	if err := p.collect(out, r.Run); err != nil {
		return nil, err
	}
	if !*r.OK && r.code() == "no-session" {
		return nil, &lostError{step: "at " + out.Stopped.Step}
	}
	if !*r.OK && noRoom(&failedError{message: r.Message}) {
		return nil, &failedError{doing: "Playing the steps", code: "full", message: review.Plain(r.Message, 400)}
	}
	// How many inputs there were comes from the recordings that were kept, never from what the script says alone.
	want := len(t.Did) + 1
	if out.Stopped == nil && !t.Short {
		want++
	}
	if len(out.kept) != want && said {
		return nil, &failedError{doing: "Playing the steps", message: fmt.Sprintf("Frostline kept %d recordings of %d, so nothing here can be trusted. %s", len(out.kept), want, review.Plain(r.Message, 300))}
	}
	return out, p.ended(ctx, out, said)
}

var (
	inTheScript = regexp.MustCompile(`\s+at <run>:\d+(:\d+)?\s*$`)                               //nolint:gochecknoglobals // a constant pattern
	lineOfOurs  = regexp.MustCompile(`^(Line|Step) \d+( \([^)]*\))? failed( after step \d+)?: `) //nolint:gochecknoglobals // a constant pattern
	ofThePhone  = regexp.MustCompile(`^(\d{1,2}:\d\d(\s?[AP]M)?|Cellular|Wi-Fi)?$`)              //nolint:gochecknoglobals // a constant pattern
)

// stoppedAt is why the steps stopped, and the words that stood on the screen then. Where in Frostline's own script that was helps nobody.
func stoppedAt(message string) (says string, onScreen []string) {
	says, words, found := strings.Cut(strings.TrimPrefix(lineOfOurs.ReplaceAllString(inTheScript.ReplaceAllString(message, ""), ""), "Error: "), " On the screen: ")
	onScreen = []string{}
	if found {
		for word := range strings.SplitSeq(words, " | ") {
			if word = review.Plain(word, 80); !ofThePhone.MatchString(word) && len(onScreen) < 12 {
				onScreen = append(onScreen, word)
			}
		}
	}
	return review.Plain(says, 400), onScreen
}

// ended looks whether the app is still there after a play, and says so when it is not.
func (p *phone) ended(ctx context.Context, out *played, said bool) error {
	var s status
	if err := p.say(ctx, "Reading the phone", &s, "status"); err != nil {
		if out.Stopped == nil || !said {
			return err
		}
		return nil // the play's own words say more than a phone that no longer answers
	}
	step := "at the start"
	if n := len(out.Inputs); n > 0 {
		step = "after " + strings.TrimSpace(out.Inputs[n-1].Verb+" "+out.Inputs[n-1].Target)
	}
	if s.lost() {
		return &lostError{step: step}
	}
	if s.Alive == nil || *s.Alive {
		if !said {
			return &failedError{doing: "Playing the steps", message: "the steps ended without an answer. " + strings.TrimSpace(out.log+" "+out.why)}
		}
		return nil
	}
	says := "The app ended by itself " + step + "."
	if why := pick(s.Exit.Reason, s.Exit.Signal); why != "" {
		says += " " + review.Plain(why, 200)
	}
	out.Troubles = append(out.Troubles, review.Trouble{Kind: review.Crash, Says: says})
	if out.Stopped == nil {
		out.Stopped = &review.Stop{Step: step, Says: "The app ended by itself.", OnScreen: []string{}}
	}
	out.Stopped.Why = "crash"
	return nil
}

// mistake is a script with a mistake in it: nothing ran.
func mistake(steps *Steps, r *runReply, line int) error {
	message := review.Plain(r.Message, 600)
	var at int
	if n := strings.Index(r.Message, "script.ts("); n >= 0 {
		_, _ = fmt.Sscanf(r.Message[n:], "script.ts(%d,", &at)
	}
	if lines := strings.Split(steps.Body, "\n"); at-line >= 0 && at-line < len(lines) {
		message = "on the line “" + strings.TrimSpace(lines[at-line]) + "”: " + message
	}
	return usage("nothing was played, because the steps have a mistake %s", message)
}

// collect takes the recordings of one run out of the account's store into this review: they are read here once, and leave the store, whose
// room and count are for what scripts keep.
func (p *phone) collect(out *played, run string) error {
	root, err := p.store()
	if err != nil {
		return err
	}
	ids, err := artifacts.OfRun(root, run)
	if err != nil {
		return fmt.Errorf("read the recordings: %w", err)
	}
	for _, id := range ids {
		data, err := artifacts.Take(root, id)
		if err != nil {
			return fmt.Errorf("read a recording: %w", err)
		}
		take, err := review.ReadTake(bytes.NewReader(data))
		if err != nil {
			return fmt.Errorf("read a recording: %w", err)
		}
		out.Takes = append(out.Takes, take)
		out.kept, out.sums, out.files = append(out.kept, review.TakeID(id)), append(out.sums, review.SumOf(data)), append(out.files, data)
	}
	return nil
}

package compare

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
)

// Answer is the JSON a command printed last, field by field as it came (an absent field is empty). A command that printed none is the zero Answer.
type Answer struct {
	OK      json.RawMessage `json:"ok"`
	Message json.RawMessage `json:"message"`
	Error   json.RawMessage `json:"error"`
	Needs   json.RawMessage `json:"needs"`
	Failure json.RawMessage `json:"failure"`
	Recipe  json.RawMessage `json:"recipe"`
}

// Invoker runs one Frostline command as the caller and returns its exit code and its answer.
type Invoker func(ctx context.Context, args []string) (int, Answer)

// Env is what a compare needs from the machine it runs on.
type Env struct {
	Invoke  Invoker
	Say     func(string)
	Cwd     string
	Home    string
	TempDir string
	Device  string // the one the call named: a next step names it
}

// Build is one side of the comparison.
type Build struct {
	Ref  string `json:"ref"`
	App  string `json:"app"`
	SHA  string `json:"sha"`
	Runs int    `json:"runs"`
}

// Timing is how long a pass took to launch and to run the flow.
type Timing struct {
	Pass    string  `json:"pass"`
	App     string  `json:"app"`
	LaunchS float64 `json:"launch_s"`
	FlowS   float64 `json:"recipe_s"`
}

// Artifacts says where the files went and how large they are.
type Artifacts struct {
	Dir     string `json:"dir"`
	Bytes   int    `json:"bytes"`
	OverCap bool   `json:"over_cap,omitempty"`
}

// Noise is how much of the comparison was left out because the base differed from itself.
type Noise struct {
	StepsUnstable int     `json:"steps_unstable"`
	PixelSharePct float64 `json:"pixel_share_pct"`
}

// Result is the answer of a compare.
type Result struct {
	ChangedSteps *[]int        `json:"changed_steps,omitempty"`
	Steps        *[]StepResult `json:"steps,omitempty"`
	Noise        *Noise        `json:"noise,omitempty"`
	Error        string        `json:"error,omitempty"`
	Cmd          string        `json:"cmd"`
	Mode         string        `json:"mode"`
	Pixels       string        `json:"pixels"`
	Flow         string        `json:"flow"`
	nextstep.Said
	Verdict    string    `json:"verdict"`
	Head       Build     `json:"head"`
	Base       Build     `json:"base"`
	Passes     []Timing  `json:"passes,omitempty"`
	Report     []string  `json:"report,omitempty"`
	Artifacts  Artifacts `json:"artifacts"`
	TookS      float64   `json:"took_s"`
	OK         bool      `json:"ok"`
	ReportOnly bool      `json:"report_only,omitempty"`
}

const (
	maxOutBytes = 25 << 20
	maxReport   = 30
	maxStepRows = 20
)

// Run compares the two builds. A flow that failed or an infrastructure failure is a Result with its exit code; a problem with the
// command itself (usage, the deadline) is an *Error. Whatever the passes wrote stays in the output directory.
func Run(ctx context.Context, o *Options, env *Env) (int, *Result, *Error) {
	began := time.Now()
	base, problem := ValidateBundle(o.BaseApp, "--base-app", env.Cwd)
	if problem != nil {
		return 0, nil, problem
	}
	head, problem := ValidateBundle(o.HeadApp, "--head-app", env.Cwd)
	if problem != nil {
		return 0, nil, problem
	}
	var approvals []Approval
	if o.Approve != "" {
		path := o.Approve
		if !filepath.IsAbs(path) {
			path = filepath.Join(env.Cwd, path)
		}
		if approvals, problem = LoadApprovals(path, o.Approve); problem != nil {
			return 0, nil, problem
		}
	}
	out := o.Out
	if out == "" {
		name := regexp.MustCompile(`[^A-Za-z0-9._-]+`).ReplaceAllString(strings.TrimSuffix(strings.TrimSuffix(filepath.Base(o.Flow), ".yaml"), ".yml"), "-")
		if name = strings.Trim(name, "-"); name == "" {
			name = "compare"
		}
		out = fmt.Sprintf("frostline-compare-%s-%s-%s", name[:min(len(name), 64)], base.Fingerprint[:7], head.Fingerprint[:7])
	}
	absOut := at(env.Cwd, out)
	stage, err := os.MkdirTemp(env.TempDir, "fl-cmp-inputs-")
	if err != nil {
		return 0, nil, &Error{Kind: "infra", Message: "cannot create compare staging directory in " + env.TempDir + ": " + reason(err).Error(), Code: 40}
	}
	defer func() { _ = os.RemoveAll(stage) }()
	flowTarget, _, problem := readFlow(o.Flow, env.Cwd)
	if problem != nil {
		return 0, nil, problem
	}
	flow, problem := StageFlow(o.Flow, stage, env.Cwd, env.Home, []string{absOut, base.Path, head.Path, stage})
	if problem != nil {
		return 0, nil, problem
	}
	err = os.MkdirAll(absOut, 0o777) // #nosec G301 -- the caller's own output directory, umask applies
	if err != nil {
		return 0, nil, &Error{Kind: "infra", Message: "cannot create " + out + ": " + reason(err).Error(), Code: 40}
	}
	result := &Result{
		Cmd: "compare", Mode: "app", Pixels: o.Pixels, Flow: flowTarget, Artifacts: Artifacts{Dir: out},
		Base: Build{Ref: filepath.Base(base.Path), App: base.Path, SHA: base.Fingerprint, Runs: 2},
		Head: Build{Ref: filepath.Base(head.Path), App: head.Path, SHA: head.Fingerprint, Runs: 1},
	}
	passes := &passRunner{o: *o, env: env, out: out, flow: flow}
	seen, timings, failure := passes.run(ctx, base.Path, head.Path)
	if failure != nil {
		switch failure.Kind {
		case "recipe-failed":
			result.Verdict, result.Error = RecipeFailed, failure.Message
			result.Said = nextstep.Frostline("test", "flow", flowTarget).Hint("once the flow passes by itself, compare again").Said(env.Device)
		case "infra":
			result.Verdict, result.Error = InfraFailed, failure.Message
		default:
			return 0, nil, failure
		}
		return failure.Code, finish(result, out, env.Cwd, nil, began), nil
	}
	result.Passes = timings
	steps, noisy := Diff(seen["a1"], seen["a2"], seen["b"], o.Pixels)
	changed := []int{}
	anyApproved := false
	share := 0.0
	for i := range steps {
		if steps[i].Verdict == Changed && approved(&steps[i], approvals) {
			steps[i].Verdict = Approved
		}
		anyApproved = anyApproved || steps[i].Verdict == Approved
		if steps[i].Verdict == Changed {
			changed = append(changed, steps[i].N)
		}
		if steps[i].Pixels != nil && steps[i].Pixels.Comparable {
			share = max(share, steps[i].Pixels.NoisePct)
		}
	}
	result.Noise = &Noise{StepsUnstable: noisy, PixelSharePct: share}
	result.Steps, result.ChangedSteps = &steps, &changed
	switch {
	case len(changed) > 0:
		result.Verdict = Changed
	case anyApproved:
		result.Verdict = Approved
	default:
		result.Verdict = Same
	}
	result.OK = len(changed) == 0
	code := Exit[result.Verdict]
	if o.ReportOnly {
		code, result.ReportOnly = 0, true
	}
	return code, finish(result, out, env.Cwd, steps, began), nil
}

type passRunner struct {
	env  *Env
	out  string
	flow string
	o    Options
}

func (p *passRunner) cli(ctx context.Context, args ...string) (int, Answer) {
	return p.env.Invoke(ctx, args)
}

// failed is a call that did not work: a nonzero exit, or an answer that says ok is false.
func failed(rc int, res *Answer) bool {
	return rc != 0 || (len(res.OK) > 0 && !truthy(res.OK))
}

// value decodes a JSON field the way Python would read it: nil for an absent field.
func value(raw json.RawMessage) any {
	var v any
	if len(raw) == 0 || json.Unmarshal(raw, &v) != nil {
		return nil
	}
	return v
}

func truthy(raw json.RawMessage) bool {
	switch x := value(raw).(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case float64:
		return x != 0
	case []any:
		return len(x) > 0
	case map[string]any:
		return len(x) > 0
	}
	return true
}

// reasonOf is the first of the message, the error and the exit code, cut to limit characters.
func reasonOf(rc int, res *Answer, limit int) string {
	for _, raw := range []json.RawMessage{res.Message, res.Error} {
		if truthy(raw) {
			return cut(pyString(raw), limit)
		}
	}
	return strconv.Itoa(rc)
}

func messageOf(rc int, res *Answer, limit int) string {
	if truthy(res.Message) {
		return cut(pyString(res.Message), limit)
	}
	return strconv.Itoa(rc)
}

func cut(text string, limit int) string {
	if runes := []rune(text); len(runes) > limit {
		return string(runes[:limit])
	}
	return text
}

// pyString prints a JSON value the way Python's str() prints it for the kinds a message can be.
func pyString(raw json.RawMessage) string {
	switch x := value(raw).(type) {
	case nil:
		return "None"
	case string:
		return x
	case bool:
		if x {
			return "True"
		}
		return "False"
	case float64:
		if x == float64(int64(x)) {
			return strconv.FormatInt(int64(x), 10)
		}
		return strconv.FormatFloat(x, 'g', -1, 64)
	}
	return string(raw)
}

func needsFullStart(res *Answer) bool {
	needs, _ := value(res.Needs).(string)
	failure, _ := value(res.Error).(string)
	return needs == "down + up" || failure == "metal-mismatch"
}

func seconds(since time.Time) float64 { return lookdiffRound(time.Since(since).Seconds()) }

func lookdiffRound(v float64) float64 {
	out, _ := strconv.ParseFloat(strconv.FormatFloat(v, 'f', 1, 64), 64)
	return out
}

// interrupted is the error of a compare stopped by Ctrl-C: its own exit code (130), not the infrastructure failure the cut call looks like.
func (p *passRunner) interrupted() *Error {
	return &Error{Kind: "interrupted", Message: "compare was interrupted; the passes done so far are in " + p.out, Code: 130}
}

func (p *passRunner) run(ctx context.Context, baseApp, headApp string) (map[string]Pass, []Timing, *Error) {
	seen := map[string]Pass{}
	var timings []Timing
	var stop time.Time
	if p.o.Deadline > 0 {
		stop = time.Now().Add(time.Duration(p.o.Deadline * float64(time.Second)))
	}
	for _, step := range []struct{ label, app string }{{"a1", baseApp}, {"a2", baseApp}, {"b", headApp}} {
		if ctx.Err() != nil {
			return nil, nil, p.interrupted()
		}
		if !stop.IsZero() && time.Now().After(stop) {
			return nil, nil, &Error{Kind: "timeout", Message: fmt.Sprintf("the %.0f s limit passed before the %s pass; the passes done so far are in %s",
				p.o.Deadline, step.label, p.out), Code: 5, Next: nextstep.Help("compare")}
		}
		dir := filepath.Join(p.out, "runs", step.label)
		err := os.MkdirAll(at(p.env.Cwd, dir), 0o777) // #nosec G301 -- the caller's own output directory
		if err != nil {
			return nil, nil, &Error{Kind: "infra", Message: "cannot create " + dir + ": " + reason(err).Error(), Code: 40}
		}
		name := filepath.Base(step.app)
		p.env.Say("compare: " + step.label + " on " + name)
		launched := time.Now()
		if failure := p.launch(ctx, step.label, step.app); failure != nil {
			if ctx.Err() != nil { // the call was cut by the interrupt, so it is not the build's failure
				return nil, nil, p.interrupted()
			}
			return nil, nil, failure
		}
		timing := Timing{Pass: step.label, App: step.app, LaunchS: seconds(launched)}
		flowBegan := time.Now()
		rc, res := p.cli(ctx, "test", "flow", p.flow, "--output", dir, "--observe")
		if rc != 0 && ctx.Err() != nil {
			return nil, nil, p.interrupted()
		}
		if rc != 0 {
			message := res.Message
			if !truthy(message) {
				if message = res.Failure; !truthy(message) {
					message = res.Recipe
				}
			}
			return nil, nil, &Error{Kind: "recipe-failed", Code: 11, Message: fmt.Sprintf("the flow %s failed on %s (%s): %s",
				filepath.Base(p.o.Flow), name, step.label, cut(pyString(message), 240))}
		}
		timing.FlowS = seconds(flowBegan)
		pass := ReadPass(at(p.env.Cwd, dir))
		if len(pass) == 0 {
			return nil, nil, &Error{Kind: "infra", Code: 40, Message: "the flow " + filepath.Base(p.o.Flow) + " ran but no step left a picture (is this kit older than `--observe`?)"}
		}
		seen[step.label] = pass
		timings = append(timings, timing)
	}
	return seen, timings, nil
}

// launch brings the app of a pass up: a1 uploads and starts the base, a2 relaunches it clean, b relaunches the head (or goes down and
// up again when the running session cannot take it) and waits for the label the head shows when it is ready.
func (p *passRunner) launch(ctx context.Context, label, app string) *Error {
	infra := func(format string, args ...any) *Error {
		return &Error{Kind: "infra", Code: 40, Message: fmt.Sprintf(format, args...)}
	}
	switch label {
	case "a1":
		if rc, res := p.cli(ctx, "up", "--app", app, "--dev", "--clear-state"); failed(rc, &res) {
			return infra("up --app %s failed: %s", app, reasonOf(rc, &res, 200))
		}
	case "a2":
		if rc, res := p.cli(ctx, "relaunch", "--clear-state"); failed(rc, &res) {
			return infra("relaunch --clear-state failed: %s", reasonOf(rc, &res, 200))
		}
	default:
		rc, res := p.cli(ctx, "relaunch", "--app", app, "--clear-state")
		if rc != 0 && needsFullStart(&res) {
			if rcDown, resDown := p.cli(ctx, "down"); rcDown != 0 {
				return infra("down failed before launching %s: %s", app, messageOf(rcDown, &resDown, 200))
			}
			rc, res = p.cli(ctx, "up", "--app", app, "--dev", "--clear-state")
		}
		if failed(rc, &res) {
			return infra("relaunch --app %s failed: %s", app, reasonOf(rc, &res, 200))
		}
		if p.o.HeadReady != "" {
			if rcWait, resWait := p.cli(ctx, "wait", p.o.HeadReady, "--timeout", "30"); failed(rcWait, &resWait) {
				return infra("head-ready label %s did not appear: %s", pyRepr(p.o.HeadReady), messageOf(rcWait, &resWait, 200))
			}
		}
	}
	return nil
}

// pyRepr quotes a label the way the report always has: single quotes unless the text holds one and no double quote.
func pyRepr(text string) string {
	if strings.Contains(text, "'") && !strings.Contains(text, `"`) {
		return `"` + text + `"`
	}
	return "'" + strings.ReplaceAll(strings.ReplaceAll(text, `\`, `\\`), "'", `\'`) + "'"
}

// at resolves a path the caller gave: as it is when absolute, else under cwd.
func at(cwd, path string) string {
	if filepath.IsAbs(path) {
		return filepath.Clean(path)
	}
	return filepath.Join(cwd, path)
}

func finish(result *Result, out, cwd string, steps []StepResult, began time.Time) *Result {
	size := writeFiles(at(cwd, out), steps)
	result.Artifacts.OverCap = size > maxOutBytes
	result.Artifacts.Bytes = size
	result.TookS = lookdiffRound(time.Since(began).Seconds())
	lines := reportLines(result)
	_ = os.WriteFile(filepath.Join(at(cwd, out), "report.md"), []byte(strings.Join(lines, "\n")+"\n"), 0o666) // #nosec G306 -- the caller's own report
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	encoder.SetIndent("", " ")
	_ = encoder.Encode(result)
	_ = os.WriteFile(filepath.Join(at(cwd, out), "result.json"), buf.Bytes(), 0o666) // #nosec G306 -- the caller's own result
	result.Report = lines
	return result
}

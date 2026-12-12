package suite

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/internal/sampler"
)

// Caller runs one frostline command as the caller, on device (none when ""), and is its exit code and the last line it printed.
// Its progress goes to progress (the terminal when nil).
type Caller func(ctx context.Context, device string, args []string, progress io.Writer) (code int, last []byte)

// Env is what a suite needs from the machine it runs on.
type Env struct {
	Call Caller
	Say  func(string)
	Now  func() time.Time
	// UpPause is the pause before an up refused as busy is tried again (default 15 s).
	UpPause time.Duration
}

// Exit codes of a suite, as one flow's: 0 every flow passed, 11 a flow failed at a step, 2 a flow the engine refused (usage). A flow
// that ended another way (the device, a timeout) is infra: it is run once more, on another device when one is healthy, and the suite
// exits with its code.
const (
	exitPassed      = 0
	exitStepFailed  = 11
	exitUsage       = 2
	exitInterrupted = 130
	upMinutes       = "60" // a flow given --app launches the app again if the session ended, so a long suite outlives this
	upAttempts      = 13   // about 3 minutes of 15 s pauses: a first up after an install builds the shared cache
)

// DevicePrefix names the suite's devices: suite-1 .. suite-N (N at most MaxDevices).
const DevicePrefix = "suite-"

// Up is how one device came up.
type Up struct {
	Device  string  `json:"device"`
	Error   string  `json:"error,omitempty"`
	Code    int     `json:"exit"`
	Seconds float64 `json:"seconds"`
	Tries   int     `json:"tries"`
	// Relaunched: the device was already up and ready (a CI job may start the suite's devices during its build) and was moved
	// to the app's build added since, with `relaunch --app`, instead of a new device.
	Relaunched bool `json:"relaunched,omitempty"`
}

// Attempt is one call of a flow.
type Attempt struct {
	Device  string  `json:"device,omitempty"`
	Message string  `json:"message,omitempty"`
	Code    int     `json:"exit"`
	Seconds float64 `json:"seconds"`
}

// Row is one flow's result.
type Row struct {
	FlowS    *float64  `json:"flow_s,omitempty"`
	File     string    `json:"file"`
	Name     string    `json:"name"`
	Device   string    `json:"device,omitempty"`
	Status   string    `json:"status"` // passed, failed, invalid, infra, not-run
	Step     string    `json:"step,omitempty"`
	Cmd      string    `json:"cmd,omitempty"`
	Error    string    `json:"error,omitempty"`
	Output   string    `json:"output,omitempty"`
	Attempts []Attempt `json:"attempts,omitempty"`
	Seconds  float64   `json:"seconds"`
}

// Summary is summary.json, and the answer of the call with --json.
type Summary struct {
	Totals  map[string]int `json:"totals"`
	Cmd     string         `json:"cmd"`
	Suite   string         `json:"suite"`
	App     string         `json:"app,omitempty"`
	Config  string         `json:"config,omitempty"`
	Output  string         `json:"output"`
	JUnit   string         `json:"junit,omitempty"`
	Ups     []Up           `json:"ups,omitempty"`
	Flows   []Row          `json:"flows"`
	Live    []string       `json:"live"`
	Devices int            `json:"devices"`
	UpS     float64        `json:"up_s"`
	FlowsS  float64        `json:"flows_s"` // from the first device up: it overlaps UpS, so UpS + FlowsS can exceed WallS
	WallS   float64        `json:"wall_s"`
	Retried int            `json:"retried"`
	Exit    int            `json:"exit"`
	OK      bool           `json:"ok"`
	DryRun  bool           `json:"dry_run,omitempty"`
}

// Run runs the suite and writes its files. Its code is the suite's exit code.
func Run(ctx context.Context, o *Options, flows []Flow, env Env) (int, *Summary, error) {
	if len(flows) == 0 {
		return 0, nil, errors.New("the suite has no flows")
	}
	if err := os.MkdirAll(filepath.Join(o.Output, "flows"), 0o755); err != nil { //nolint:gosec // the caller's own results folder
		return 0, nil, fmt.Errorf("make the output folder: %w", err)
	}
	s := &Summary{Cmd: "test flow", Suite: o.Dir, App: o.App, Config: o.Config, Output: o.Output, DryRun: o.DryRun, Devices: o.Devices,
		Live: []string{}, Totals: map[string]int{}}
	start := env.Now()
	rows := make([]Row, len(flows))
	for i, f := range flows {
		rows[i] = Row{File: f.Rel, Name: f.Name, Status: "not-run"}
	}
	p := newPool()
	for i, f := range flows {
		if f.Pin && !o.DryRun {
			p.pins = append(p.pins, &work{i: i})
		} else {
			p.queue = append(p.queue, &work{i: i})
		}
	}
	defer context.AfterFunc(ctx, p.wake)()
	var wg sync.WaitGroup
	var devices, started []string
	var flowsStart time.Time
	// join puts a device whose up is done in the pool at once: it runs flows while the other devices still come up.
	join := func(device string) {
		if len(devices) == 0 {
			flowsStart = env.Now()
		}
		devices = append(devices, device)
		p.join(env, device)
		wg.Add(1)
		go func() {
			defer wg.Done()
			runDevice(ctx, env, o, flows, rows, p, device)
		}()
	}
	if o.DryRun {
		join("")
	} else {
		defer func() {
			// Every device whose up was tried goes down, even when the call was interrupted or the up failed half way: a CI job
			// leaves nothing running. A down of a device that never came up is harmless, and only a live device's failed down is told.
			// The flows are over by now: Run waits for every device before it returns.
			downCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Minute)
			defer cancel()
			for _, d := range started {
				if code, last := env.Call(downCtx, d, []string{"down"}, nil); code != 0 && slices.Contains(devices, d) {
					env.Say(fmt.Sprintf("down %s: exit %d %s", d, code, message(last)))
				}
			}
		}()
		// Every up starts at once (the core starts devices in parallel), and each device joins as its own up ends. Only this
		// goroutine touches started, devices and s.Ups.
		type upDone struct {
			up Up
			i  int
		}
		n := o.Devices
		if ctx.Err() != nil { // interrupted before the first up: no device to start or to take down
			n = 0
		}
		ups := make(chan upDone, n)
		s.Ups = make([]Up, n)
		for i := range n {
			name := DevicePrefix + fmt.Sprint(i+1)
			started = append(started, name)
			go func() {
				ups <- upDone{bringUp(ctx, env, name, o.App, o.AdoptUp, filepath.Join(o.Output, "up-"+name+".log")), i}
			}()
		}
		for range n {
			d := <-ups
			s.Ups[d.i] = d.up
			if d.up.Code == 0 {
				join(d.up.Device)
			}
		}
		for _, up := range s.Ups { // in device order
			if up.Code == 0 {
				s.Live = append(s.Live, up.Device)
			}
		}
	}
	p.allJoined()
	s.UpS = seconds(env.Now().Sub(start)) // until the last up ended
	if len(devices) == 0 {
		s.WallS = seconds(env.Now().Sub(start))
		code := exitInterrupted
		if len(s.Ups) != 0 && ctx.Err() == nil {
			code = s.Ups[len(s.Ups)-1].Code
		}
		s.Exit, s.Flows = code, rows
		count(s)
		return code, s, write(s)
	}
	wg.Wait()
	for _, w := range p.left() { // interrupted before a retry: the flow's row is its last try
		rows[w.i] = finishRow(env, o, flows[w.i], w.tries)
	}
	s.FlowsS = seconds(env.Now().Sub(flowsStart)) // from the first device's join, so it overlaps the ups of the devices after it
	s.WallS = seconds(env.Now().Sub(start))
	s.Flows = rows
	count(s)
	s.Exit = exitCode(ctx, rows)
	s.OK = s.Exit == exitPassed
	return s.Exit, s, write(s)
}

// runDevice runs flows on device until the pool has none left for it.
func runDevice(ctx context.Context, env Env, o *Options, flows []Flow, rows []Row, p *pool, device string) {
	for {
		w, pin := p.next(ctx, device)
		if w == nil {
			return
		}
		w.tries = append(w.tries, runTry(ctx, env, o, flows[w.i], device, len(w.tries)+1))
		a := w.tries[len(w.tries)-1]
		infra := !o.DryRun && ctx.Err() == nil && isInfra(a.Code)
		retry := infra && len(w.tries) < 2
		if !retry {
			rows[w.i] = finishRow(env, o, flows[w.i], w.tries)
		} else {
			env.Say(fmt.Sprintf("RETRY   %s  %s exit %d %s; it runs once more, on another device if one is healthy", flows[w.i].Rel, device, a.Code,
				clip(a.Message, 300)))
		}
		p.settle(env, device, w, pin, retry)
	}
}

// bringUp starts one device with the app. An up the box refuses as busy (a launch it cannot run beside the others) is tried again
// after a pause. Its progress goes to log, not the terminal: the ups run at once, and their progress lines do not name the device.
// With adopt (--adopt-up), a device that is already up and ready (a CI job may start the suite's devices during its build, on the
// build it added last time; `up` refuses it as busy with the device's own session) is moved to the build the app's name has now with
// `relaunch --app`, which keeps its device host; a relaunch it refuses (no device host, or a build that needs a new session) means a
// `down` and a new up. Without it, such a device is busy like any other: tried again, then failed.
func bringUp(ctx context.Context, env Env, device, app string, adopt bool, log string) Up {
	up := Up{Device: device}
	progress := io.Discard
	file, err := os.Create(log) // #nosec G304 -- a file in the caller's own results folder
	if err == nil {
		defer func() { _ = file.Close() }()
		progress = file
	}
	t0 := env.Now()
	var last []byte
	pause := env.UpPause
	if pause == 0 {
		pause = 15 * time.Second
	}
	retry := sampler.Steps(sampler.Retry, pause)
	downed := false
	for up.Tries = 1; ; up.Tries++ {
		up.Code, last = env.Call(ctx, device, []string{"up", app, "--minutes", upMinutes}, progress)
		if adopt && up.Code != 0 && liveOn(last, device) {
			if downed { // a down that answered done, and the device still up: never run flows on the build it started with
				up.Code, last = 1, []byte(`{"ok":false,"message":"the device was still up with an earlier build after its down"}`)
				break
			}
			up.Code, last = env.Call(ctx, device, []string{"relaunch", "--app", app}, progress)
			if up.Code == 0 || ctx.Err() != nil {
				up.Relaunched = up.Code == 0
				break
			}
			env.Say(fmt.Sprintf("up %s: it was already up, and relaunch --app refused the new build (%s); down, then up", device, clip(message(last), 200)))
			if up.Code, last = env.Call(ctx, device, []string{"down", "--wait"}, progress); up.Code != 0 || ctx.Err() != nil {
				break
			}
			downed = true
			continue
		}
		if up.Code == 0 || up.Tries >= upAttempts || !busy(last) || ctx.Err() != nil {
			break
		}
		env.Say(fmt.Sprintf("up %s: the box refused it as busy (%s); trying again in %s", device, clip(message(last), 200), retry.Steps[0]))
		_ = retry.Wait(ctx)
	}
	up.Seconds = seconds(env.Now().Sub(t0))
	switch {
	case up.Code != 0:
		up.Error = message(last)
		env.Say(fmt.Sprintf("up %s: exit %d %s", device, up.Code, up.Error))
	case up.Relaunched:
		env.Say(fmt.Sprintf("up %s: %.1f s (it was already up: relaunched on the app's new build)", device, up.Seconds))
	default:
		env.Say(fmt.Sprintf("up %s: %.1f s", device, up.Seconds))
	}
	return up
}

// liveOn says an up was refused as busy because device itself is up and ready: its own session holds it.
func liveOn(last []byte, device string) bool {
	type holder struct {
		Device string `json:"device"`
		State  string `json:"state"`
	}
	var answer struct {
		Error   string   `json:"error"`
		Session string   `json:"session"`
		Holders []holder `json:"holders"`
	}
	if json.Unmarshal(last, &answer) != nil || answer.Error != "busy" || answer.Session == "" {
		return false
	}
	return slices.ContainsFunc(answer.Holders, func(h holder) bool { return h.Device == device && h.State == "ready" })
}

// flowOut is the folder of a flow's results.
func flowOut(o *Options, f Flow) string {
	return filepath.Join(o.Output, "flows", strings.TrimSuffix(strings.ReplaceAll(f.Rel, "/", "__"), filepath.Ext(f.Rel)))
}

// isInfra is whether a try ended for a reason other than a step, a usage error or a pass: the device, a timeout. Such a flow runs
// once more, on another device when one is healthy.
func isInfra(code int) bool {
	return code != exitPassed && code != exitStepFailed && code != exitUsage
}

// runTry runs try n of one flow on device.
func runTry(ctx context.Context, env Env, o *Options, f Flow, device string, n int) Attempt {
	out := flowOut(o, f)
	args := []string{"test", "flow", filepath.Join(o.Dir, filepath.FromSlash(f.Rel)), "--flow-root", o.Dir}
	if o.DryRun {
		args = append(args, "--dry-run")
	} else {
		if _, err := os.Lstat(out); err == nil {
			_ = os.Rename(out, fmt.Sprintf("%s.try%d", out, n-1))
		}
		args = append(args, "--app", o.App, "--output", out)
	}
	args = append(args, o.Pass...)
	a0 := env.Now()
	code, last := callLogged(ctx, env, device, args, fmt.Sprintf("%s.try%d.log", out, n))
	return Attempt{Device: device, Code: code, Seconds: seconds(env.Now().Sub(a0)), Message: message(last)}
}

// finishRow is one flow's row from its tries, and tells it.
func finishRow(env Env, o *Options, f Flow, tries []Attempt) Row {
	final := tries[len(tries)-1]
	row := Row{File: f.Rel, Name: f.Name, Device: final.Device, Attempts: tries}
	for _, a := range tries {
		row.Seconds += a.Seconds
	}
	row.Seconds = math.Round(row.Seconds*10) / 10
	switch final.Code {
	case exitPassed:
		row.Status = "passed"
	case exitStepFailed:
		row.Status = "failed"
	case exitUsage:
		row.Status = "invalid"
	default:
		row.Status = "infra"
	}
	if !o.DryRun {
		row.Output = flowOut(o, f)
		readReport(&row, filepath.Join(row.Output, "report.json"))
	}
	if row.Status != "passed" && row.Error == "" {
		row.Error = final.Message
	}
	line := fmt.Sprintf("%-7s %s  %.1f s", strings.ToUpper(row.Status), f.Rel, row.Seconds)
	if row.Device != "" {
		line += "  " + row.Device
	}
	if row.Status != "passed" {
		line += "  " + clip(strings.TrimSpace(row.Step+" "+row.Cmd+": "+row.Error), 300)
	}
	env.Say(line)
	return row
}

// callLogged runs one flow call with its step-by-step progress in a log file next to its folder: flows run in parallel, and their
// progress interleaved on one terminal reads as nothing.
func callLogged(ctx context.Context, env Env, device string, args []string, log string) (int, []byte) {
	file, err := os.Create(log) // #nosec G304 -- a file in the caller's own results folder
	if err != nil {
		return env.Call(ctx, device, args, io.Discard)
	}
	defer func() { _ = file.Close() }()
	return env.Call(ctx, device, args, file)
}

// readReport takes the flow's time and its failed step from the report the flow left in its folder.
func readReport(row *Row, file string) {
	data, err := os.ReadFile(file) // #nosec G304 -- the folder this suite named for the flow
	if err != nil {
		return
	}
	var report struct {
		Name  string   `json:"name"`
		FlowS *float64 `json:"flow_s"`
		Steps []struct {
			N      string `json:"n"`
			Cmd    string `json:"cmd"`
			Status string `json:"status"`
			Error  string `json:"error"`
		} `json:"steps"`
	}
	if json.Unmarshal(data, &report) != nil {
		return
	}
	if report.Name != "" {
		row.Name = report.Name
	}
	row.FlowS = report.FlowS
	// The deepest failed step says the most: a failed runFlow step holds the nested step that failed.
	for _, st := range report.Steps {
		if st.Status == "failed" && (row.Step == "" || strings.Count(st.N, ".") > strings.Count(row.Step, ".")) {
			row.Step, row.Cmd = st.N, st.Cmd
			if st.Error != "" {
				row.Error = st.Error
			}
		}
	}
}

func exitCode(ctx context.Context, rows []Row) int {
	code := exitPassed
	for i := range rows {
		r := &rows[i]
		if ctx.Err() != nil && r.Status != "passed" && r.Status != "failed" && r.Status != "invalid" {
			return exitInterrupted // a flow the interrupt stopped, or one whose retry it kept from running
		}
		switch r.Status {
		case "infra":
			return r.Attempts[len(r.Attempts)-1].Code
		case "failed":
			code = exitStepFailed
		case "invalid":
			if code == exitPassed {
				code = exitUsage
			}
		}
	}
	return code
}

func count(s *Summary) {
	for i := range s.Flows {
		r := &s.Flows[i]
		s.Totals[r.Status]++
		if len(r.Attempts) > 1 {
			s.Retried++
		}
	}
}

// busy is whether the box refused an up as busy: a launch it cannot run beside the others (a solo session, a stale launch).
func busy(last []byte) bool {
	var answer struct {
		Error string `json:"error"`
		Code  string `json:"code"`
	}
	_ = json.Unmarshal(last, &answer)
	return answer.Error == "busy" || answer.Code == "busy"
}

// message is the message of a command's JSON answer, or the line itself.
func message(last []byte) string {
	var answer struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(last, &answer) == nil && answer.Message != "" {
		return clip(answer.Message, 1000)
	}
	return clip(strings.TrimSpace(string(last)), 1000)
}

func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n] + "..."
}

func seconds(d time.Duration) float64 {
	return float64(d.Round(100*time.Millisecond).Milliseconds()) / 1000
}

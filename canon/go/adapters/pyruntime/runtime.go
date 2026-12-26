package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"frostline/ports"
)

// ProtocolVersion is the version of the request the runtime's one entry point (`frostline _runtime`) serves. A runtime of
// another version refuses the request and names it.
const ProtocolVersion = 1

// Runtime is ports.Runtime over the Python runtime: each method is one typed request, one process, as the caller. The request is
// the only thing on the process's standard input (one JSON object, then EOF) and the answer is the object on the last line of its
// standard output, as every step of the CLI answers. Nothing of a request is ever a command line, so a secret in it cannot show in
// a process listing. The process is started by Runner with the core's marker (CoreStepEnv), which only the core's own children
// carry: a caller cannot speak this protocol (service/authz.InternalStep refuses the name and the CLI refuses a process without the
// marker).
type Runtime struct {
	CLI StdinCapturer
	// Jobs starts the runtime's detached jobs (Runner.Detach); nil starts none.
	Jobs Detacher
}

// Detacher starts the wrapper for a job the core does not wait for (Runner.Detach).
type Detacher interface {
	Detach(ctx context.Context, argv []string, env map[string]string) (ports.Started, error)
}

var _ ports.Runtime = Runtime{}

// call asks the runtime for one method on behalf of the verb that serves the call (up, relaunch or down).
func (r Runtime) call(ctx context.Context, as ports.RunAs, serves, method string, spec any) (map[string]json.RawMessage, error) {
	return r.callSaying(ctx, as, serves, method, spec, nil)
}

// callSaying is call, with say told what the runtime says to the person who waits while it runs.
func (r Runtime) callSaying(ctx context.Context, as ports.RunAs, serves, method string, spec any, say func(string)) (map[string]json.RawMessage, error) {
	var body bytes.Buffer
	enc := json.NewEncoder(&body)
	enc.SetEscapeHTML(false) // a launch secret is the size the budget measured it as
	if err := enc.Encode(struct {
		Spec   any    `json:"spec"`
		Method string `json:"method"`
		V      int    `json:"v"`
	}{Spec: spec, Method: method, V: ProtocolVersion}); err != nil {
		return nil, fmt.Errorf("the runtime request %s: %w", method, err)
	}
	out, runErr := r.CLI.CaptureStdin(ctx, stepArgv(as, "_runtime", serves, nil, as.Solo), as.Env, &body, say)
	return decodeStep(out, runErr, method)
}

// field reads the typed value of one key of an answer; an absent key leaves into as it was.
func field(obj map[string]json.RawMessage, key string, into any) error {
	raw, ok := obj[key]
	if !ok {
		return nil
	}
	if err := json.Unmarshal(raw, into); err != nil {
		return fmt.Errorf("the runtime's %s is not as expected: %w", key, err)
	}
	return nil
}

func bootRequest(spec *ports.BootSpec) (launchReq, error) {
	w, err := launchWords(spec, "app_path", "app_build", "app_copy", "app_receipt", "secrets", "launch", "recipe_read_only", "stands_in", "started_by")
	return launchReq{Words: w, AppPath: spec.AppPath, AppBuild: spec.AppBuild, AppCopy: spec.AppCopy, AppReceipt: spec.AppReceipt, Secrets: spec.Secrets, Launch: spec.Launch, RecipeReadOnly: spec.RecipeReadOnly, StandsIn: spec.StandsIn, StartedBy: spec.StartedBy}, err
}

// launchReq is a launch's request: the words of its `up`, the registry app an uploaded folder was installed as and which build (or
// the copy of a device's own build), its secrets, the launch token of the claim it settles, whether it may replace the app's saved
// launch options, whether it stands in for a device, and who asked for it; no word of the grammar carries the last five.
type launchReq struct {
	Secrets        map[string]string `json:"secrets,omitempty"`
	StartedBy      *ports.Starter    `json:"started_by,omitempty"`
	AppPath        string            `json:"app_path,omitempty"`
	AppBuild       string            `json:"app_build,omitempty"`
	AppCopy        string            `json:"app_copy,omitempty"`
	AppReceipt     string            `json:"app_receipt,omitempty"`
	Launch         string            `json:"launch,omitempty"`
	Words          []string          `json:"words"`
	RecipeReadOnly bool              `json:"recipe_read_only,omitempty"`
	StandsIn       bool              `json:"stands_in,omitempty"`
}

// Admit implements ports.Booter.
func (r Runtime) Admit(ctx context.Context, as ports.RunAs, spec *ports.BootSpec) error {
	req, err := bootRequest(spec)
	if err != nil {
		return err
	}
	_, err = r.call(ctx, as, "up", "boot.admit", &req)
	return err
}

// Boot implements ports.Booter.
func (r Runtime) Boot(ctx context.Context, as ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	req, err := bootRequest(spec)
	if err != nil {
		return ports.Launch{}, err
	}
	obj, err := r.callSaying(ctx, as, "up", "boot.launch", &req, spec.Say)
	if err != nil {
		return ports.Launch{}, err
	}
	if raw, ok := obj["done"]; ok {
		var done ports.Report
		if json.Unmarshal(raw, &done) != nil || done == nil {
			return ports.Launch{}, fmt.Errorf("the runtime answered a launch's end that is not an object")
		}
		return ports.Launch{Done: done}, nil
	}
	raw, ok := obj["launch"]
	if !ok {
		return ports.Launch{}, fmt.Errorf("the runtime answered neither a launch nor its end")
	}
	var l struct {
		Session  string          `json:"session"`
		Device   string          `json:"device"`
		Token    json.RawMessage `json:"token"`
		WaitS    float64         `json:"wait_s"`
		PID      int             `json:"pid"`
		Standby  bool            `json:"standby"`
		Uncached bool            `json:"uncached"`
	}
	if err := json.Unmarshal(raw, &l); err != nil || l.Session == "" || len(l.Token) == 0 {
		return ports.Launch{}, fmt.Errorf("the runtime answered a launch with no session")
	}
	return ports.Launch{Session: l.Session, Device: l.Device, Token: l.Token, WaitS: l.WaitS, PID: l.PID, Standby: l.Standby, Uncached: l.Uncached}, nil
}

// Settle implements ports.Booter.
func (r Runtime) Settle(ctx context.Context, as ports.RunAs, spec *ports.BootSpec, launch *ports.Launch, seen ports.Observed) (ports.Report, error) {
	req, err := bootRequest(spec)
	if err != nil {
		return nil, err
	}
	return r.report(r.call(ctx, as, "up", "boot.settle", struct {
		Spec      *launchReq      `json:"spec"`
		Transient map[string]int  `json:"transient"`
		Token     json.RawMessage `json:"token"`
		Running   bool            `json:"running"`
	}{Spec: &req, Token: launch.Token, Transient: seen.Transient, Running: seen.Running}))
}

// Relaunch implements ports.Booter.
func (r Runtime) Relaunch(ctx context.Context, as ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error) {
	w, err := launchWords(spec, "app_path", "app_build")
	if err != nil {
		return nil, err
	}
	return r.report(r.call(ctx, as, "relaunch", "boot.relaunch", &launchReq{Words: w, AppPath: spec.AppPath, AppBuild: spec.AppBuild}))
}

func (r Runtime) report(obj map[string]json.RawMessage, err error) (ports.Report, error) {
	if err != nil {
		return nil, err
	}
	return obj, nil
}

// jobWords are a job's command line after the target's device (frostline_parser's hidden verbs); nil for a job it does not know.
func jobWords(job ports.Job) []string {
	switch job {
	case ports.JobAfterDown:
		return []string{"_cache-kick", "--after-down"}
	case ports.JobRetention:
		return []string{"_cache-kick", "--retention"}
	case ports.JobCacheBuild:
		return []string{"_cache-kick", "--build"}
	case ports.JobOrderDue:
		return []string{"_cache-kick", "--order-due"}
	default:
		return nil
	}
}

// Start implements ports.RuntimeJobs: the job's verb on the target's device, detached (Runner.Detach).
func (r Runtime) Start(ctx context.Context, as ports.RunAs, job ports.Job) (ports.Started, error) {
	words := jobWords(job)
	if words == nil {
		return ports.Started{}, fmt.Errorf("no runtime job %q", job)
	}
	if r.Jobs == nil {
		return ports.Started{}, errors.New("this runtime starts no jobs")
	}
	started, err := r.Jobs.Detach(ctx, stepArgv(as, words[0], "", words[1:], as.Solo), as.Env)
	if err != nil {
		return ports.Started{}, fmt.Errorf("start %s: %w", job, err)
	}
	return started, nil
}

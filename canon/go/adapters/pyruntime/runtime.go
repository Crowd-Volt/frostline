package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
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
type Runtime struct{ CLI StdinCapturer }

var _ ports.Runtime = Runtime{}

// call asks the runtime for one method on behalf of the verb that serves the call (up, relaunch or down).
func (r Runtime) call(ctx context.Context, as ports.RunAs, serves, method string, spec any) (map[string]json.RawMessage, error) {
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
	out, runErr := r.CLI.CaptureStdin(ctx, stepArgv(as, "_runtime", serves, nil, as.Solo), as.Env, &body)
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
	w, err := launchWords(spec, "app_path", "secrets", "launch")
	return launchReq{Words: w, AppPath: spec.AppPath, Secrets: spec.Secrets, Launch: spec.Launch}, err
}

// launchReq is a launch's request: the words of its `up`, the registry app an uploaded folder was installed as, its secrets, and
// the launch token of the claim it settles, which no word of the grammar carries.
type launchReq struct {
	Secrets map[string]string `json:"secrets,omitempty"`
	AppPath string            `json:"app_path,omitempty"`
	Launch  string            `json:"launch,omitempty"`
	Words   []string          `json:"words"`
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
	obj, err := r.call(ctx, as, "up", "boot.launch", &req)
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
		Session string          `json:"session"`
		Device  string          `json:"device"`
		Token   json.RawMessage `json:"token"`
		WaitS   float64         `json:"wait_s"`
		PID     int             `json:"pid"`
		Standby bool            `json:"standby"`
	}
	if err := json.Unmarshal(raw, &l); err != nil || l.Session == "" || len(l.Token) == 0 {
		return ports.Launch{}, fmt.Errorf("the runtime answered a launch with no session")
	}
	return ports.Launch{Session: l.Session, Device: l.Device, Token: l.Token, WaitS: l.WaitS, PID: l.PID, Standby: l.Standby}, nil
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
	w, err := launchWords(spec, "app_path")
	if err != nil {
		return nil, err
	}
	return r.report(r.call(ctx, as, "relaunch", "boot.relaunch", &launchReq{Words: w, AppPath: spec.AppPath}))
}

func (r Runtime) report(obj map[string]json.RawMessage, err error) (ports.Report, error) {
	if err != nil {
		return nil, err
	}
	return obj, nil
}

// stopReq is one stop request: the words of the `down` every stop carries, and what a phase adds (the protocol validates, per method,
// which of them may be present).
type stopReq struct {
	StartedBefore *float64        `json:"started_before,omitempty"`
	PoolEpoch     *int            `json:"pool_epoch,omitempty"`
	Session       string          `json:"session,omitempty"`
	Why           string          `json:"why,omitempty"`
	Message       string          `json:"message,omitempty"`
	Sid           string          `json:"sid,omitempty"`
	Execs         json.RawMessage `json:"execs,omitempty"`
	Audio         json.RawMessage `json:"audio,omitempty"`
	Timeout       float64         `json:"timeout"`
	Started       float64         `json:"started,omitempty"`
	FinishBy      float64         `json:"finish_by,omitempty"`
	Unclaimed     bool            `json:"unclaimed,omitempty"`
	NoRefill      bool            `json:"no_refill,omitempty"`
	Wait          bool            `json:"wait,omitempty"`
	AliveAtDown   bool            `json:"alive_at_down,omitempty"`
}

func words(w ports.StopSpec) stopReq {
	return stopReq{StartedBefore: w.StartedBefore, Session: w.Session, Why: w.Why, Timeout: w.Timeout, Unclaimed: w.Unclaimed,
		NoRefill: w.NoRefill, Wait: w.Wait}
}

func (r Runtime) stop(ctx context.Context, as ports.RunAs, method string, spec any) (map[string]json.RawMessage, error) {
	return r.call(ctx, as, "down", method, spec)
}

// Begin implements ports.Stopper.
func (r Runtime) Begin(ctx context.Context, as ports.RunAs, w ports.StopSpec) (ports.StopBegin, error) {
	obj, err := r.stop(ctx, as, "stop.begin", words(w))
	if err != nil {
		return ports.StopBegin{}, err
	}
	var out ports.StopBegin
	if err := field(obj, "pool_epoch", &out.PoolEpoch); err != nil {
		return ports.StopBegin{}, err
	}
	return out, field(obj, "overlay", &out.Overlay)
}

// Refuse implements ports.Stopper.
func (r Runtime) Refuse(ctx context.Context, as ports.RunAs, w ports.StopSpec, message string) error {
	req := words(w)
	req.Message = message
	_, err := r.stop(ctx, as, "stop.refuse", &req)
	return err
}

// Ask implements ports.Stopper.
func (r Runtime) Ask(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.StopAsk, error) {
	req := words(w)
	req.Sid = sid
	obj, err := r.stop(ctx, as, "stop.ask", &req)
	if err != nil {
		return ports.StopAsk{}, err
	}
	var out ports.StopAsk
	if _, changed := obj["changed"]; changed {
		out.Changed = true
		return out, field(obj, "current", &out.Current)
	}
	out.By, out.ExecsStopped, out.Audio = obj["by"], obj["execs_stopped"], obj["audio"]
	return out, field(obj, "alive_at_down", &out.AliveAtDown)
}

// teardown is what a stop answered: the typed values the verb decides by, and the whole of it.
func teardown(obj map[string]json.RawMessage, err error) (ports.Teardown, error) {
	if err != nil {
		return ports.Teardown{}, err
	}
	raw, err := json.Marshal(obj)
	if err != nil {
		return ports.Teardown{}, fmt.Errorf("the teardown: %w", err)
	}
	var out ports.Teardown
	if err := json.Unmarshal(raw, &out); err != nil {
		return ports.Teardown{}, fmt.Errorf("the teardown: %w", err)
	}
	return out, nil
}

// Reap implements ports.Stopper.
func (r Runtime) Reap(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.Teardown, error) {
	req := words(w)
	req.Sid = sid
	return teardown(r.stop(ctx, as, "stop.reap", &req))
}

// Finish implements ports.Stopper.
func (r Runtime) Finish(ctx context.Context, as ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error) {
	req := words(w)
	req.Sid, req.Started, req.FinishBy, req.AliveAtDown, req.PoolEpoch = sid, in.Started, in.Deadline, in.AliveAtDown, in.PoolEpoch
	if len(in.Execs) > 0 && string(in.Execs) != "null" {
		req.Execs = in.Execs
	}
	if len(in.Audio) > 0 && string(in.Audio) != "null" {
		req.Audio = in.Audio
	}
	return teardown(r.stop(ctx, as, "stop.finish", &req))
}

// End implements ports.Stopper.
func (r Runtime) End(ctx context.Context, as ports.RunAs) error {
	_, err := r.stop(ctx, as, "stop.end", struct{}{})
	return err
}

// AllBegin implements ports.Stopper.
func (r Runtime) AllBegin(ctx context.Context, as ports.RunAs) (json.RawMessage, error) {
	obj, err := r.stop(ctx, as, "stop.all-begin", struct{}{})
	if err != nil {
		return nil, err
	}
	return obj["withdrawn"], nil
}

// AllEnd implements ports.Stopper.
func (r Runtime) AllEnd(ctx context.Context, as ports.RunAs, in ports.AllEnd) (ports.AllEnded, error) {
	obj, err := r.stop(ctx, as, "stop.all-end", struct {
		Prefixes []string    `json:"prefixes"`
		Meant    [][2]string `json:"meant"`
		Timeout  float64     `json:"timeout"`
		Wait     bool        `json:"wait,omitempty"`
	}{Prefixes: nonNil(in.Prefixes), Meant: nonNil(in.Meant), Timeout: in.Timeout, Wait: in.Wait}) // lists, never null: a null is not iterable
	if err != nil {
		return ports.AllEnded{}, err
	}
	out := ports.AllEnded{Freed: obj["freed"], Left: obj["left"], Others: obj["others"]}
	for key, into := range map[string]any{"live": &out.Live, "waited": &out.Waited, "settled": &out.Settled} {
		if e := field(obj, key, into); e != nil {
			return ports.AllEnded{}, e
		}
	}
	return out, nil
}

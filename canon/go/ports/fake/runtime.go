package fake

import (
	"context"
	"encoding/json"
	"sync"

	"frostline/ports"
)

// Call is one request a Runtime was asked: the method as the protocol names it, who it ran as, and the typed spec it was given (the
// one of Boot, Relaunch and Stop that the method takes).
type Call struct {
	Boot     *ports.BootSpec
	Relaunch *ports.RelaunchSpec
	Stop     *ports.StopSpec
	// Method is the request's name as the protocol writes it, Run the run a state question names and Seconds a stats window.
	Method  string
	Run     string
	As      ports.RunAs
	Seconds float64
}

// Runtime is ports.Runtime without a runtime: every method records its call and answers what its hook says, or a plain success
// when it has none. A verb is developed and tested against it with no lab and no Python. It is safe for concurrent use.
type Runtime struct {
	AdmitFn    func(as ports.RunAs, spec *ports.BootSpec) error
	BootFn     func(as ports.RunAs, spec *ports.BootSpec) (ports.Launch, error)
	SettleFn   func(as ports.RunAs, spec *ports.BootSpec, launch *ports.Launch, seen ports.Observed) (ports.Report, error)
	RelaunchFn func(as ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error)

	BeginFn    func(as ports.RunAs, w ports.StopSpec) (ports.StopBegin, error)
	RefuseFn   func(as ports.RunAs, w ports.StopSpec, message string) error
	AskFn      func(as ports.RunAs, w ports.StopSpec, sid string) (ports.StopAsk, error)
	ReapFn     func(as ports.RunAs, w ports.StopSpec, sid string) (ports.Teardown, error)
	FinishFn   func(as ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error)
	EndFn      func(as ports.RunAs) error
	AllBeginFn func(as ports.RunAs) (ports.AllBegun, error)
	StartFn    func(as ports.RunAs, job ports.Job) (ports.Started, error)
	// ReleaseStableFn answers ReleaseStable (nil: none released).
	ReleaseStableFn func(as ports.RunAs) json.RawMessage

	StatusFn     func(as ports.RunAs) (ports.Report, error)
	BackgroundFn func(as ports.RunAs) (ports.Background, error)
	AppPIDFn     func(as ports.RunAs) (int, error)
	StatsFn      func(as ports.RunAs, seconds float64) (ports.Report, error)
	RunDoneFn    func(as ports.RunAs, run string) (ports.RunEnd, error)
	ThreadsFn    func(as ports.RunAs, seconds float64) (ports.Report, error)
	WayOutFn     func(as ports.RunAs, free, want uint64) (ports.WayOut, error)
	DoctorFn     func(as ports.RunAs, q *ports.DoctorQuery) (ports.Report, error)

	calls []Call
	mu    sync.Mutex
}

var _ ports.Runtime = (*Runtime)(nil)

// Calls are the requests so far, in order.
func (r *Runtime) Calls() []Call {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]Call(nil), r.calls...)
}

// Methods are the names of the requests so far, in order.
func (r *Runtime) Methods() []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := make([]string, len(r.calls))
	for i, c := range r.calls {
		out[i] = c.Method
	}
	return out
}

func (r *Runtime) note(c *Call) {
	r.mu.Lock()
	r.calls = append(r.calls, *c)
	r.mu.Unlock()
}

// TeardownOf is a teardown as the runtime would report the JSON object doc: its typed values read from the fields.
func TeardownOf(doc string) ports.Teardown {
	var t ports.Teardown
	if err := json.Unmarshal([]byte(doc), &t); err != nil {
		panic("fake: a teardown that is not a JSON object: " + doc) //nolint:forbidigo // a test's own mistake, at its first line
	}
	return t
}

// ReportOf is a report as the runtime would compose the JSON object doc.
func ReportOf(doc string) ports.Report { return TeardownOf(doc).Report }

// Admit implements ports.Booter.
func (r *Runtime) Admit(_ context.Context, as ports.RunAs, spec *ports.BootSpec) error {
	r.note(&Call{Method: "boot.admit", As: as, Boot: spec})
	if r.AdmitFn != nil {
		return r.AdmitFn(as, spec)
	}
	return nil
}

// Boot implements ports.Booter.
func (r *Runtime) Boot(_ context.Context, as ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	r.note(&Call{Method: "boot.launch", As: as, Boot: spec})
	if r.BootFn != nil {
		return r.BootFn(as, spec)
	}
	return ports.Launch{Session: "s1", Token: json.RawMessage(`{}`), WaitS: 1}, nil
}

// Settle implements ports.Booter.
func (r *Runtime) Settle(_ context.Context, as ports.RunAs, spec *ports.BootSpec, launch *ports.Launch, seen ports.Observed) (ports.Report, error) {
	r.note(&Call{Method: "boot.settle", As: as, Boot: spec})
	if r.SettleFn != nil {
		return r.SettleFn(as, spec, launch, seen)
	}
	return ReportOf(`{"ok":true,"session":"` + launch.Session + `","state":"ready"}`), nil
}

// Relaunch implements ports.Booter.
func (r *Runtime) Relaunch(_ context.Context, as ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error) {
	r.note(&Call{Method: "boot.relaunch", As: as, Relaunch: spec})
	if r.RelaunchFn != nil {
		return r.RelaunchFn(as, spec)
	}
	return ReportOf(`{"ok":true,"relaunch_s":1}`), nil
}

// Begin implements ports.Stopper.
func (r *Runtime) Begin(_ context.Context, as ports.RunAs, w ports.StopSpec) (ports.StopBegin, error) {
	r.note(&Call{Method: "stop.begin", As: as, Stop: &w})
	if r.BeginFn != nil {
		return r.BeginFn(as, w)
	}
	return ports.StopBegin{}, nil
}

// Refuse implements ports.Stopper.
func (r *Runtime) Refuse(_ context.Context, as ports.RunAs, w ports.StopSpec, message string) error {
	r.note(&Call{Method: "stop.refuse", As: as, Stop: &w})
	if r.RefuseFn != nil {
		return r.RefuseFn(as, w, message)
	}
	return nil
}

// Ask implements ports.Stopper.
func (r *Runtime) Ask(_ context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.StopAsk, error) {
	r.note(&Call{Method: "stop.ask", As: as, Stop: &w})
	if r.AskFn != nil {
		return r.AskFn(as, w, sid)
	}
	return ports.StopAsk{By: json.RawMessage(`{}`)}, nil
}

// Reap implements ports.Stopper.
func (r *Runtime) Reap(_ context.Context, as ports.RunAs, w ports.StopSpec, sid string) (ports.Teardown, error) {
	r.note(&Call{Method: "stop.reap", As: as, Stop: &w})
	if r.ReapFn != nil {
		return r.ReapFn(as, w, sid)
	}
	return TeardownOf(`{"ok":true,"session":"` + sid + `","state":"ended","already":true}`), nil
}

// Finish implements ports.Stopper.
func (r *Runtime) Finish(_ context.Context, as ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error) {
	r.note(&Call{Method: "stop.finish", As: as, Stop: &w})
	if r.FinishFn != nil {
		return r.FinishFn(as, w, sid, in)
	}
	return TeardownOf(`{"ok":true,"session":"` + sid + `","state":"ended"}`), nil
}

// Start implements ports.RuntimeJobs: a job that has already ended unless StartFn says otherwise.
func (r *Runtime) Start(_ context.Context, as ports.RunAs, job ports.Job) (ports.Started, error) {
	r.note(&Call{Method: "job." + string(job), As: as})
	if r.StartFn != nil {
		return r.StartFn(as, job)
	}
	exited := make(chan struct{})
	close(exited)
	return ports.Started{PID: 1, Exited: exited}, nil
}

// End implements ports.Stopper.
func (r *Runtime) End(_ context.Context, as ports.RunAs) error {
	r.note(&Call{Method: "stop.end", As: as})
	if r.EndFn != nil {
		return r.EndFn(as)
	}
	return nil
}

// AllBegin implements ports.Stopper.
func (r *Runtime) AllBegin(_ context.Context, as ports.RunAs) (ports.AllBegun, error) {
	r.note(&Call{Method: "stop.all-begin", As: as})
	if r.AllBeginFn != nil {
		return r.AllBeginFn(as)
	}
	return ports.AllBegun{Withdrawn: json.RawMessage("[]")}, nil
}

// ReleaseStable implements ports.Stopper.
func (r *Runtime) ReleaseStable(_ context.Context, as ports.RunAs) json.RawMessage {
	r.note(&Call{Method: "stop.release-stable", As: as})
	if r.ReleaseStableFn != nil {
		return r.ReleaseStableFn(as)
	}
	return json.RawMessage("[]")
}

// Status implements ports.Reader.
func (r *Runtime) Status(_ context.Context, as ports.RunAs) (ports.Report, error) {
	r.note(&Call{Method: "state.status", As: as})
	if r.StatusFn != nil {
		return r.StatusFn(as)
	}
	return ports.Report{}, nil
}

// Background implements ports.Reader.
func (r *Runtime) Background(_ context.Context, as ports.RunAs) (ports.Background, error) {
	r.note(&Call{Method: "state.background", As: as})
	if r.BackgroundFn != nil {
		return r.BackgroundFn(as)
	}
	return ports.Background{}, nil
}

// AppPID implements ports.Reader.
func (r *Runtime) AppPID(_ context.Context, as ports.RunAs) (int, error) {
	r.note(&Call{Method: "state.app-pid", As: as})
	if r.AppPIDFn != nil {
		return r.AppPIDFn(as)
	}
	return 0, nil
}

// Stats implements ports.Reader.
func (r *Runtime) Stats(_ context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	r.note(&Call{Method: "state.stats", As: as, Seconds: seconds})
	if r.StatsFn != nil {
		return r.StatsFn(as, seconds)
	}
	return ports.Report{}, nil
}

// RunDone implements ports.Reader.
func (r *Runtime) RunDone(_ context.Context, as ports.RunAs, run string) (ports.RunEnd, error) {
	r.note(&Call{Method: "state.run-done", As: as, Run: run})
	if r.RunDoneFn != nil {
		return r.RunDoneFn(as, run)
	}
	return ports.RunEnd{Run: run}, nil
}

// Threads implements ports.Reader.
func (r *Runtime) Threads(_ context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	r.note(&Call{Method: "state.threads", As: as, Seconds: seconds})
	if r.ThreadsFn != nil {
		return r.ThreadsFn(as, seconds)
	}
	return ports.Report{}, nil
}

// WayOut implements ports.Reader.
func (r *Runtime) WayOut(_ context.Context, as ports.RunAs, free, want uint64) (ports.WayOut, error) {
	r.note(&Call{Method: "state.way-out", As: as})
	if r.WayOutFn != nil {
		return r.WayOutFn(as, free, want)
	}
	return ports.WayOut{}, nil
}

// Doctor implements ports.Reader.
func (r *Runtime) Doctor(_ context.Context, as ports.RunAs, q *ports.DoctorQuery) (ports.Report, error) {
	r.note(&Call{Method: "state.doctor", As: as})
	if r.DoctorFn != nil {
		return r.DoctorFn(as, q)
	}
	return ports.Report{}, nil
}

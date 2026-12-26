package pyruntime

import (
	"context"
	"encoding/json"
	"fmt"
	"os"

	"frostline/internal/teambox"
	"frostline/ports"
)

var _ ports.Reader = Runtime{}

// state asks the runtime one read-only question about the device the caller means.
func (r Runtime) state(ctx context.Context, as ports.RunAs, method string, spec any) (map[string]json.RawMessage, error) {
	obj, err := r.call(ctx, as, "state", method, spec)
	for _, key := range []string{"cmd", "ms"} { // the CLI's own name and clock are nobody's answer (ok is: the verbs answer it)
		delete(obj, key)
	}
	return obj, err
}

// Status implements ports.Reader.
func (r Runtime) Status(ctx context.Context, as ports.RunAs) (ports.Report, error) {
	return r.report(r.state(ctx, as, "state.status", struct{}{}))
}

// Background implements ports.Reader.
func (r Runtime) Background(ctx context.Context, as ports.RunAs) (ports.Background, error) {
	obj, err := r.state(ctx, as, "state.background", struct{}{})
	if err != nil {
		return ports.Background{}, err
	}
	out := ports.Background{Job: obj["background"], Cache: obj["shared_cache"]}
	if err := field(obj, "ready", &out.Ready); err != nil {
		return ports.Background{}, err
	}
	if err := field(obj, "devices_up", &out.DevicesUp); err != nil {
		return ports.Background{}, err
	}
	return out, field(obj, "standbys", &out.Standbys)
}

// AppPID implements ports.Reader.
func (r Runtime) AppPID(ctx context.Context, as ports.RunAs) (int, error) {
	obj, err := r.state(ctx, as, "state.app-pid", struct{}{})
	if err != nil {
		return 0, err
	}
	var pid *int
	if err := field(obj, "app_pid", &pid); err != nil {
		return 0, err
	}
	if pid == nil {
		return 0, nil
	}
	return *pid, nil
}

// Stats implements ports.Reader.
func (r Runtime) Stats(ctx context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	return r.report(r.state(ctx, as, "state.stats", struct {
		Seconds float64 `json:"seconds"`
	}{seconds}))
}

// RunDone implements ports.Reader.
func (r Runtime) RunDone(ctx context.Context, as ports.RunAs, run string) (ports.RunEnd, error) {
	obj, err := r.state(ctx, as, "state.run-done", struct {
		Run string `json:"run"`
	}{run})
	if err != nil {
		return ports.RunEnd{}, err
	}
	var out ports.RunEnd
	if err := field(obj, "run", &out.Run); err != nil {
		return ports.RunEnd{}, err
	}
	if _, stopped := obj["stop"]; stopped {
		out.Stop = &ports.RunStop{}
		return out, field(obj, "stop", out.Stop)
	}
	if _, ok := obj["done"]; !ok {
		return ports.RunEnd{}, fmt.Errorf("the runtime answered a run's end with neither done nor stop")
	}
	if err := field(obj, "done", &out.Done); err != nil {
		return ports.RunEnd{}, err
	}
	if len(obj["seen"]) > 0 {
		if err := json.Unmarshal(obj["seen"], &out.Seen); err != nil {
			return ports.RunEnd{}, fmt.Errorf("the runtime's seen is not as expected: %w", err)
		}
	}
	return out, nil
}

// Threads implements ports.Reader.
func (r Runtime) Threads(ctx context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	return r.report(r.state(ctx, as, "state.threads", struct {
		Seconds float64 `json:"seconds"`
	}{seconds}))
}

// WayOut implements ports.Reader.
func (r Runtime) WayOut(ctx context.Context, as ports.RunAs, free, want uint64) (ports.WayOut, error) {
	obj, err := r.state(ctx, as, "state.way-out", struct {
		FreeGB float64 `json:"free_gb"`
		WantGB float64 `json:"want_gb"`
	}{float64(free) / 1e9, float64(want) / 1e9})
	if err != nil {
		return ports.WayOut{}, err
	}
	var out ports.WayOut
	for name, to := range map[string]*string{"cleared": &out.Cleared, "why": &out.Why, "next": &out.Next} {
		if err := field(obj, name, to); err != nil {
			return ports.WayOut{}, err
		}
	}
	return out, field(obj, "hint", &out.Hint)
}

// teamRecords are the namespace record and the host's membership record that tell a team box (a test points them elsewhere).
var teamRecords = [2]string{teambox.NamespaceRecord, teambox.File} //nolint:gochecknoglobals // a test points them elsewhere

// Doctor implements ports.Reader.
func (r Runtime) Doctor(ctx context.Context, as ports.RunAs, q *ports.DoctorQuery) (ports.Report, error) {
	mountinfo, _ := os.ReadFile("/proc/self/mountinfo") //nolint:errcheck // unreadable: no hidepid row, the step runs
	return r.doctorWith(ctx, as, q, mountinfo, accountGroups())
}

// doctorWith is Doctor on this mount table and these groups. The core runs in the account's namespace, whose /etc/frostline holds
// no team.json: teambox reads the namespace record's `team` there.
func (r Runtime) doctorWith(ctx context.Context, as ports.RunAs, q *ports.DoctorQuery, mountinfo []byte, groups []int) (ports.Report, error) {
	return r.doctor(ctx, as, q, mountinfo, groups, teambox.Is(teamRecords[0], teamRecords[1]))
}

package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strconv"

	"frostline/ports"
)

// stepReader is a ports.Reader that answers each question from the document the runtime would have printed for it: the table the
// older tests of status, stats and wait were written against, kept so their expectations still read as the runtime's own words.
type stepReader func(phase string, flags []string) (map[string]json.RawMessage, error)

var _ ports.Reader = stepReader(nil)

func (f stepReader) Status(_ context.Context, _ ports.RunAs) (ports.Report, error) {
	return f("status", nil)
}

func (f stepReader) Stats(_ context.Context, _ ports.RunAs, seconds float64) (ports.Report, error) {
	return f("stats", []string{"--seconds", strconv.FormatFloat(seconds, 'g', -1, 64)})
}

func (f stepReader) Background(_ context.Context, _ ports.RunAs) (ports.Background, error) {
	obj, err := f("background", nil)
	if err != nil {
		return ports.Background{}, err
	}
	out := ports.Background{Job: obj["background"], Cache: obj["shared_cache"]}
	_ = json.Unmarshal(obj["ready"], &out.Ready)
	_ = json.Unmarshal(obj["devices_up"], &out.DevicesUp)
	_ = json.Unmarshal(obj["standbys"], &out.Standbys)
	return out, nil
}

func (f stepReader) AppPID(_ context.Context, _ ports.RunAs) (int, error) {
	obj, err := f("app-pid", nil)
	if err != nil {
		return 0, err
	}
	var pid int
	_ = json.Unmarshal(obj["app_pid"], &pid)
	return pid, nil
}

func (f stepReader) WayOut(_ context.Context, _ ports.RunAs, _, _ uint64) (ports.WayOut, error) {
	return ports.WayOut{}, nil
}

func (f stepReader) RunDone(_ context.Context, _ ports.RunAs, run string) (ports.RunEnd, error) {
	obj, err := f("run-done", []string{"--arg=" + run})
	if err != nil {
		return ports.RunEnd{}, err
	}
	out := ports.RunEnd{Run: run}
	if raw, ok := obj["stop"]; ok {
		out.Stop = &ports.RunStop{}
		_ = json.Unmarshal(raw, out.Stop)
		_ = json.Unmarshal(obj["run"], &out.Run)
		return out, nil
	}
	_ = json.Unmarshal(obj["done"], &out.Done)
	_ = json.Unmarshal(obj["seen"], &out.Seen)
	return out, nil
}

func (f stepReader) Threads(_ context.Context, _ ports.RunAs, seconds float64) (ports.Report, error) {
	return f("threads", []string{"--seconds", strconv.FormatFloat(seconds, 'g', -1, 64)})
}

func (f stepReader) Doctor(_ context.Context, _ ports.RunAs, _ *ports.DoctorQuery) (ports.Report, error) {
	return f("doctor", nil)
}

package hostfacts

import (
	"context"
	"encoding/json"
	"testing"

	"frostline/domain/model"
	"frostline/domain/status"
)

type scopeBook struct {
	noRunDocs
	records map[string]json.RawMessage
	owners  map[string]string
}

func (b scopeBook) Sessions(context.Context) (map[string]json.RawMessage, error) {
	return b.records, nil
}

func (b scopeBook) SessionDoc(_ context.Context, key string) ([]byte, bool, error) {
	doc, found := b.records[key]
	return doc, found, nil
}

func (b scopeBook) DeviceOwner(_ context.Context, device string) (string, bool, error) {
	owner, found := b.owners[device]
	return owner, found, nil
}

func (b scopeBook) RunOwner(_ context.Context, run string) (string, bool, error) {
	owner, found := b.owners["run:"+run]
	return owner, found, nil
}

func TestTimeScaleIsTheDeviceRecordsAndOneWithoutIt(t *testing.T) {
	t.Parallel()
	scope := &DeviceScope{Book: scopeBook{records: map[string]json.RawMessage{
		SoloSessionKey: json.RawMessage(`{"time_scale":{"n":3}}`), "slow": json.RawMessage(`{"time_scale":{"n":20}}`),
		"plain": json.RawMessage(`{"id":"r"}`),
	}}}
	for device, want := range map[string]model.TimeScale{"": 3, "slow": 20, "plain": 1, "nothing": 1} {
		if got, err := scope.TimeScale(t.Context(), device); err != nil || got != want {
			t.Fatalf("%q: %d, %v, want %d", device, got, err, want)
		}
	}
}

func TestLiveDevicesAreTheSupervisedSessions(t *testing.T) {
	t.Parallel()
	row := func(id, state string) json.RawMessage {
		return json.RawMessage(`{"id":"` + id + `","state":"` + state + `","supervisor_pid":7}`)
	}
	scope := &DeviceScope{
		Book: scopeBook{records: map[string]json.RawMessage{
			SoloSessionKey: row("a", "ready"), "two": row("b", "launching"), "gone": row("c", "ready"), "done": row("d", "ended"),
			"broke": row("e", "failed"), "bgcache": row("f", "ready"), "torn": json.RawMessage(`{`),
		}},
		alive: func(s *status.Session) bool { return s.ID != "c" },
	}
	if got, err := scope.LiveDevices(t.Context()); err != nil || got != 2 {
		t.Fatalf("%d live devices, %v, want 2", got, err)
	}
}

// Current is the run a device's record names and whether it is live: what holds a started device's claim (REVIEW-2017 K1, K2).
func TestCurrentIsTheDeviceRecordsLiveRun(t *testing.T) {
	t.Parallel()
	scope := &DeviceScope{Book: scopeBook{records: map[string]json.RawMessage{
		"up":    json.RawMessage(`{"id":"agent-1-up","state":"ready","supervisor_pid":7}`),
		"ended": json.RawMessage(`{"id":"agent-2-ended","state":"ended","supervisor_pid":7}`),
		"dead":  json.RawMessage(`{"id":"agent-3-dead","state":"ready","supervisor_pid":8}`),
	}}, alive: func(s *status.Session) bool { return s.PID == 7 }}
	for device, want := range map[string]struct {
		run  string
		live bool
	}{"up": {"agent-1-up", true}, "ended": {"agent-2-ended", false}, "dead": {"agent-3-dead", false}, "nothing": {"", false}, "": {"", false}} {
		if run, live := scope.Current(t.Context(), device); run != want.run || live != want.live {
			t.Errorf("%q: %q %v, want %q %v", device, run, live, want.run, want.live)
		}
	}
}

package hostfacts

import (
	"context"
	"encoding/json"
	"slices"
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

// OwnLive is own_live_devices: ended, failed, unsupervised, solo, another member's and unclaimed standby devices are out.
func TestOwnLiveIsPythonsOwnLiveDevices(t *testing.T) {
	t.Parallel()
	record := func(state, extra string) json.RawMessage {
		return json.RawMessage(`{"id":"r","state":"` + state + `"` + extra + `}`)
	}
	book := scopeBook{records: map[string]json.RawMessage{
		SoloSessionKey: record("ready", ""), "a": record("ready", ""), "a-2": record("starting", ""),
		"a-3": record("ended", ""), "a-4": record("failed", ""), "a-5": record("ready", `,"boot_id":"dead"`),
		"a-6": record("ready", `,"standby":{"pool":"p","claimed_at":null}`),
		"a-7": record("ready", `,"standby":{"pool":"p","claimed_at":12.5}`),
		"b":   record("ready", ""), "free": record("ready", ""),
	}, owners: map[string]string{SoloSessionKey: "alice", "a": "alice", "a-2": "alice", "a-3": "alice", "a-4": "alice",
		"a-5": "alice", "a-6": "alice", "a-7": "alice", "b": "bob"}}
	scope := &DeviceScope{Book: book, State: "/var/lib/frostline", alive: func(s *status.Session) bool { return s.BootID != "dead" }}
	got, err := scope.OwnLive(t.Context(), "alice")
	if err != nil || !slices.Equal(got, []string{"a", "a-2", "a-7"}) {
		t.Fatalf("live %v, %v", got, err)
	}
}

func TestRunOwnedNeedsTheDevicesSessionAndItsRunOwner(t *testing.T) {
	t.Parallel()
	const state = "/var/lib/frostline"
	session := json.RawMessage(`{"id":"r1","run":"` + state + `/runs/r1","device":"a","state":"ready"}`)
	book := scopeBook{records: map[string]json.RawMessage{"a": session}, owners: map[string]string{"run:r1": "alice"}}
	scope := &DeviceScope{Book: book, State: state}
	for _, tc := range []struct {
		device, account string
		want            bool
	}{{"a", "alice", true}, {"a", "bob", false}, {"a", "", false}, {"b", "alice", false}} {
		if got, err := scope.RunOwned(t.Context(), tc.device, tc.account); err != nil || got != tc.want {
			t.Errorf("%s as %q: %v, %v", tc.device, tc.account, got, err)
		}
	}
}

// Only the caller's own records are read: another member's record that cannot be parsed never fails this member's list, and
// the caller's own does.
func TestOwnLiveReadsOnlyTheCallersRecords(t *testing.T) {
	t.Parallel()
	bad := json.RawMessage(`{"id":"r","state":"ready","standby":false}`) // a record status.ParseSession refuses
	good := json.RawMessage(`{"id":"r","state":"ready"}`)
	alive := func(*status.Session) bool { return true }
	scope := func(records map[string]json.RawMessage) *DeviceScope {
		return &DeviceScope{State: "/var/lib/frostline", alive: alive, Book: scopeBook{records: records,
			owners: map[string]string{"a": "alice", "a-2": "alice", "bob": "bob"}}}
	}
	got, err := scope(map[string]json.RawMessage{"a": good, "bob": bad, "free": bad}).OwnLive(t.Context(), "alice")
	if err != nil || !slices.Equal(got, []string{"a"}) {
		t.Fatalf("another member's and an unowned bad record: live %v, %v", got, err)
	}
	if _, err := scope(map[string]json.RawMessage{"a": good, "a-2": bad}).OwnLive(t.Context(), "alice"); err == nil {
		t.Fatal("the caller's own unparsable record was skipped")
	}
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

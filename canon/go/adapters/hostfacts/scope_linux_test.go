package hostfacts

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"sync"
	"testing"
	"time"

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

// liveBook is a ScopeBook whose records change between calls. Sessions hands out the stored slices themselves, as a book that
// reuses its buffers would.
type liveBook struct {
	records map[string]json.RawMessage
	noRunDocs
	mu sync.Mutex
}

func (b *liveBook) set(key string, raw json.RawMessage) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if raw == nil {
		delete(b.records, key)
		return
	}
	b.records[key] = raw
}

func (b *liveBook) Sessions(context.Context) (map[string]json.RawMessage, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return maps.Clone(b.records), nil
}

func (b *liveBook) SessionDoc(_ context.Context, key string) ([]byte, bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	doc, found := b.records[key]
	return doc, found, nil
}

func (*liveBook) DeviceOwner(context.Context, string) (string, bool, error) { return "", false, nil }
func (*liveBook) RunOwner(context.Context, string) (string, bool, error)    { return "", false, nil }

func liveRow(id, state string) json.RawMessage {
	return json.RawMessage(`{"id":"` + id + `","state":"` + state + `","supervisor_pid":7}`)
}

// reference is LiveDevices without the reuse of parses: what the count must be for the book as it is.
func reference(t *testing.T, b *liveBook, alive func(*status.Session) bool) int {
	t.Helper()
	records, _ := b.Sessions(t.Context())
	up := 0
	for key, raw := range records {
		s, err := status.ParseSession(raw)
		if err == nil && !slices.Contains(internalDevices, key) && s.State != "ended" && s.State != "failed" && alive(s) {
			up++
		}
	}
	return up
}

// A record that is created, changed (also to bytes of the same length), torn, mended, deleted or moved to another key between
// two counts is counted as it is now; a supervisor that dies between two counts of the same record is not counted.
func TestLiveDevicesSeeEveryChangeToTheRecords(t *testing.T) {
	t.Parallel()
	book := &liveBook{records: map[string]json.RawMessage{}}
	dead := map[int]bool{}
	var deadMu sync.Mutex
	alive := func(s *status.Session) bool { deadMu.Lock(); defer deadMu.Unlock(); return !dead[s.PID] }
	scope := &DeviceScope{Book: book, alive: alive}
	count := func(want int, step string) {
		t.Helper()
		if got, err := scope.LiveDevices(t.Context()); err != nil || got != want {
			t.Fatalf("%s: %d live, %v, want %d", step, got, err, want)
		}
	}
	count(0, "empty")
	book.set("a", liveRow("ra", "ready"))
	count(1, "create")
	book.set("a", liveRow("ra", "ended"))
	count(0, "modify to ended")
	book.set("a", liveRow("ra", "ready"))
	count(1, "modify back")
	book.set("a", liveRow("rb", "ready")) // the same length, other bytes
	count(1, "same length")
	book.set("a", liveRow("rb", "faile")) // the same length, a state that counts
	count(1, "same length, other state")
	book.set("a", json.RawMessage(`{"id":"rb","state":"failed"`))
	count(0, "torn")
	book.set("a", liveRow("rb", "ready"))
	count(1, "mended")
	book.set("a", nil)
	book.set("bgcache", liveRow("rb", "ready")) // renamed to an internal key
	count(0, "rename to an internal key")
	book.set("bgcache", nil)
	book.set("b", liveRow("rb", "ready"))
	count(1, "rename to a device")
	book.set("b", nil)
	count(0, "delete")
	book.set("c", liveRow("rc", "ready"))
	count(1, "re-create")
	deadMu.Lock()
	dead[7] = true
	deadMu.Unlock()
	count(0, "supervisor died, record unchanged")
}

// The book may reuse the buffer it handed out: a record rewritten in place, in the same slice, is parsed again.
func TestLiveDevicesKeepTheirOwnCopyOfARecord(t *testing.T) {
	t.Parallel()
	raw := liveRow("ra", "ready")
	book := &liveBook{records: map[string]json.RawMessage{"a": raw}}
	scope := &DeviceScope{Book: book, alive: func(*status.Session) bool { return true }}
	if got, _ := scope.LiveDevices(t.Context()); got != 1 {
		t.Fatalf("%d live, want 1", got)
	}
	copy(raw, liveRow("ra", "ended"))
	if got, _ := scope.LiveDevices(t.Context()); got != 0 {
		t.Fatalf("a record rewritten in its buffer: %d live, want 0", got)
	}
}

// An unchanged record is not parsed again.
func TestLiveDevicesReuseTheParseOfAnUnchangedRecord(t *testing.T) {
	t.Parallel()
	book := &liveBook{records: map[string]json.RawMessage{"a": liveRow("ra", "ready"), "b": liveRow("rb", "ready")}}
	scope := &DeviceScope{Book: book, alive: func(*status.Session) bool { return true }}
	_, _ = scope.LiveDevices(t.Context())
	first := *scope.parsed.Load()
	book.set("b", liveRow("rb", "ended"))
	_, _ = scope.LiveDevices(t.Context())
	second := *scope.parsed.Load()
	if first["a"].session != second["a"].session {
		t.Error("the unchanged record was parsed again")
	}
	if first["b"].session == second["b"].session || second["b"].session.State != "ended" {
		t.Error("the changed record was not parsed again")
	}
	book.set("b", nil)
	_, _ = scope.LiveDevices(t.Context())
	if kept := *scope.parsed.Load(); len(kept) != 1 {
		t.Errorf("%d parses kept for 1 record: a deleted record's parse is kept", len(kept))
	}
}

// Counts that race with writers and with each other never answer from a record that is not in the book: after the writers
// stop, every count agrees with a count that parses everything again, and while they run no count is out of range.
func TestLiveDevicesUnderConcurrentChanges(t *testing.T) {
	t.Parallel()
	book := &liveBook{records: map[string]json.RawMessage{}}
	alive := func(s *status.Session) bool { return s.PID == 7 }
	scope := &DeviceScope{Book: book, alive: alive}
	const keys = 6
	var wg sync.WaitGroup
	stop := make(chan struct{})
	for w := range 3 {
		wg.Go(func() {
			states := []string{"ready", "ended", "launching", "failed"}
			for i := 0; ; i++ {
				select {
				case <-stop:
					return
				default:
				}
				key := fmt.Sprintf("d%d", (i+w)%keys)
				switch i % 5 {
				case 4:
					book.set(key, nil)
				default:
					book.set(key, liveRow(fmt.Sprintf("r%d", i), states[(i+w)%len(states)]))
				}
			}
		})
	}
	for range 4 {
		wg.Go(func() {
			for range 300 {
				if got, err := scope.LiveDevices(t.Context()); err != nil || got < 0 || got > keys {
					t.Errorf("%d live, %v", got, err)
					return
				}
			}
		})
	}
	time.Sleep(50 * time.Millisecond)
	close(stop)
	wg.Wait()
	for range 3 {
		if got, _ := scope.LiveDevices(t.Context()); got != reference(t, book, alive) {
			t.Fatalf("%d live after the writers stopped, want %d", got, reference(t, book, alive))
		}
		book.set("d0", liveRow("last", "ready"))
	}
}

// A plain `up` that moved to a free device because only tool devices were up (L4-0232 c) stamps plain_moved in its record. A call
// that names no device then acts on that device while the solo session is not live (release-ready 12-14 H25: a plain `look` after
// such an up answered "no current device session" and a plain `down` left the app running).
func TestPlainDeviceIsTheLiveDeviceAPlainUpMovedTo(t *testing.T) {
	t.Parallel()
	row := func(id, state string, extra string) json.RawMessage {
		return json.RawMessage(`{"id":"` + id + `","state":"` + state + `","supervisor_pid":7` + extra + `}`)
	}
	alive := func(s *status.Session) bool { return s.ID != "dead" }
	for name, tc := range map[string]struct {
		records map[string]json.RawMessage
		want    string
	}{
		"moved": {map[string]json.RawMessage{"flb-u1000": row("tool", "ready", `,"exec_host":{"idle_s":600}`),
			"d1": row("app", "ready", `,"plain_moved":true,"t_up":10`)}, "d1"},
		"newest of two": {map[string]json.RawMessage{"d1": row("a", "ready", `,"plain_moved":true,"t_up":10`),
			"d2": row("b", "ready", `,"plain_moved":true,"t_up":20`)}, "d2"},
		"solo live wins": {map[string]json.RawMessage{SoloSessionKey: row("solo", "ready", ""),
			"d1": row("app", "ready", `,"plain_moved":true,"t_up":10`)}, ""},
		"solo ended": {map[string]json.RawMessage{SoloSessionKey: row("solo", "ended", ""),
			"d1": row("app", "ready", `,"plain_moved":true,"t_up":10`)}, "d1"},
		"named device":  {map[string]json.RawMessage{"d1": row("app", "ready", `,"t_up":10`)}, ""},
		"moved, ended":  {map[string]json.RawMessage{"d1": row("app", "ended", `,"plain_moved":true,"t_up":10`)}, ""},
		"moved, dead":   {map[string]json.RawMessage{"d1": row("dead", "ready", `,"plain_moved":true,"t_up":10`)}, ""},
		"moved, false":  {map[string]json.RawMessage{"d1": row("app", "ready", `,"plain_moved":false,"t_up":10`)}, ""},
		"internal only": {map[string]json.RawMessage{"bgcache": row("bg", "ready", `,"plain_moved":true,"t_up":10`)}, ""},
	} {
		scope := &DeviceScope{Book: scopeBook{records: tc.records}, alive: alive}
		got, err := scope.PlainDevice(t.Context())
		if err != nil || got != tc.want {
			t.Errorf("%s: %q, %v, want %q", name, got, err, tc.want)
		}
	}
}

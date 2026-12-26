package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

type boostStub struct {
	devices []string
	mu      sync.Mutex
}

func (b *boostStub) Begin(device string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.devices = append(b.devices, device)
}

// A launch that started tells the share launch boost which device it took (the boost decides the rest); a refused one tells it
// nothing.
func TestAStartedLaunchTellsTheBoostItsDevice(t *testing.T) {
	t.Parallel()
	boot := &recLauncher{Runtime: &fake.Runtime{}, device: "d7"}
	boost := &boostStub{}
	h := &Up{Runtime: boot, Sessions: emptySessions{}, Boost: boost}
	h.Judge = func() service.Judge { return service.Judge{} }
	c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if len(boost.devices) != 1 || boost.devices[0] != "d7" {
		t.Fatalf("boost told %v, want [d7]", boost.devices)
	}

	refused := &boostStub{}
	h = &Up{Runtime: &recLauncher{Runtime: &fake.Runtime{}}, Sessions: emptySessions{}, Boost: refused,
		Slots: &gateStub{refusal: &ports.SlotRefusal{Scope: "box", Message: "this box already runs 24 devices, its limit"}}}
	c = &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if len(refused.devices) != 0 {
		t.Fatalf("a refused launch told the boost %v", refused.devices)
	}
}

// mergeStore is a session store of records by key whose merge files the named fields over the record of the doc's session, as
// the core's store does; any other call panics (the nil Store).
type mergeStore struct {
	Store
	docs map[string][]byte
}

func (m *mergeStore) Session(_ context.Context, key string) ([]byte, int64, bool, error) {
	doc, found := m.docs[key]
	return doc, 1, found, nil
}

func (m *mergeStore) MergeSession(_ context.Context, key string, doc []byte, fields []string, _ map[string]json.RawMessage,
	_ ...lifecycle.BoxState) (bool, int64, error) {
	stored, found := m.docs[key]
	if !found {
		return false, 1, nil
	}
	in, cur := map[string]json.RawMessage{}, map[string]json.RawMessage{}
	if err := json.Unmarshal(doc, &in); err != nil {
		return false, 0, fmt.Errorf("merge doc: %w", err)
	}
	if err := json.Unmarshal(stored, &cur); err != nil {
		return false, 0, fmt.Errorf("stored doc: %w", err)
	}
	if cur == nil || string(in["id"]) != string(cur["id"]) {
		return false, 1, nil
	}
	for _, f := range fields {
		cur[f] = in[f]
	}
	merged, err := json.Marshal(cur)
	if err != nil {
		return false, 0, fmt.Errorf("merge: %w", err)
	}
	m.docs[key] = merged
	return true, 2, nil
}

func (*mergeStore) IsRecordError(error) bool { return false }

// The runtime's write that claims a warm-pool standby (frostline_warm_pool._up_warm: state launching and standby.claimed_at over
// the free standby's record) starts the claimed launch: the _session merge tells the share launch boost its device, once. The
// `up` that claimed it answers only when the claimed app is ready, so its own Begin comes too late (it reads a ready record). The
// standby's own boot, the supervisor's later writes of the claimed record, a claim the store did not write and the claim's
// rollback tell it nothing.
func TestAMergeThatClaimsAStandbyStartsItsLaunchBoost(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	free := `{"id":"s1","state":"launching","standby":{"idle_s":1800}}`
	claimed := `{"id":"s1","state":"launching","standby":{"idle_s":1800,"claimed_at":1700000000.5}}`
	store := &mergeStore{docs: map[string][]byte{"d1": []byte(free)}}
	boost := &boostStub{}
	h := &Session{Store: store, State: t.TempDir(), Boost: boost}
	merge := func(doc string, fields ...string) {
		t.Helper()
		names, merr := json.Marshal(fields)
		if merr != nil {
			t.Fatal(merr)
		}
		raw, merr := json.Marshal(map[string]string{"action": "merge", "device": "d1", "doc": doc, "fields": string(names)})
		if merr != nil {
			t.Fatal(merr)
		}
		args, derr := service.NativeDecoders(&cat)["_session"](raw)
		if derr != nil {
			t.Fatal(derr)
		}
		if reply, herr := h.Handle(t.Context(), &service.Request{Args: args}); herr != nil || reply.Code != 0 {
			t.Fatalf("merge: code %d, err %v", reply.Code, herr)
		}
	}
	told := func() []string {
		boost.mu.Lock()
		defer boost.mu.Unlock()
		return append([]string(nil), boost.devices...)
	}

	merge(`{"id":"s1","state":"standby","standby":{"idle_s":1800}}`, "state", "standby")               // the supervisor's flip of a free standby
	merge(`{"id":"s9","state":"launching","standby":{"claimed_at":1700000000.5}}`, "state", "standby") // another session's: not written
	if got := told(); len(got) != 0 {
		t.Fatalf("a free standby's writes told the boost %v", got)
	}
	merge(claimed, "state", "standby", "app")
	if got := told(); fmt.Sprint(got) != "[d1]" {
		t.Fatalf("the claim told the boost %v, want [d1]", got)
	}
	merge(`{"id":"s1","state":"first-ui","standby":{"idle_s":1800,"claimed_at":1700000000.5}}`, "state", "standby")
	merge(`{"id":"s1","state":"ready"}`, "state")
	merge(free, "state", "standby") // a rollback of the claim
	if got := told(); fmt.Sprint(got) != "[d1]" {
		t.Fatalf("the claim's later writes told the boost %v, want only the claim's [d1]", got)
	}
}

// A phone kept ready whose supervisor this core does not reach (the core was stopped while the phone started, and the supervisor's
// control channel went with it) is not given to anybody: it would come up, and look, tap and the live view would get no answer. The
// claim is refused as a stale session and nothing is written; the same claim of one the core reaches is written. Only a claim asks.
func TestAClaimOfAStandbyThisCoreDoesNotReachIsRefused(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, state := range []string{"standby", "launching"} { // ready, and still booting
		free := `{"id":"s1","state":"` + state + `","standby":{"idle_s":1800},"supervisor_pid":7,"supervisor_ino":8}`
		store := &mergeStore{docs: map[string][]byte{"d1": []byte(free)}}
		reached, asked := false, []string{}
		h := &Session{Store: store, State: t.TempDir(), Reached: func(_ context.Context, record []byte) bool {
			asked = append(asked, string(record))
			return reached
		}}
		merge := func(doc, fields string) service.Reply {
			t.Helper()
			raw, merr := json.Marshal(map[string]string{"action": "merge", "device": "d1", "doc": doc, "fields": fields})
			if merr != nil {
				t.Fatal(merr)
			}
			args, derr := service.NativeDecoders(&cat)["_session"](raw)
			if derr != nil {
				t.Fatal(derr)
			}
			reply, herr := h.Handle(t.Context(), &service.Request{Args: args})
			if herr != nil {
				t.Fatal(herr)
			}
			return reply
		}
		claim := `{"id":"s1","state":"launching","standby":{"idle_s":1800,"claimed_at":1700000000.5}}`
		reply := merge(claim, `["state","standby"]`)
		if reply.Code != 20 || reply.Err == nil || reply.Err.Code != wire.CodeStaleSession || !strings.Contains(reply.Err.Message, "does not answer") {
			t.Fatalf("%s: the claim of an unreached standby: %+v (%+v)", state, reply, reply.Err)
		}
		if got := string(store.docs["d1"]); got != free {
			t.Fatalf("%s: a refused claim wrote %s", state, got)
		}
		if len(asked) != 1 || asked[0] != free {
			t.Fatalf("%s: asked about %q, want the standby's own record once", state, asked)
		}
		merge(`{"id":"s1","state":"`+state+`","standby":{"idle_s":1800,"ready_s":2}}`, `["state","standby"]`) // the supervisor's own write
		if len(asked) != 1 {
			t.Fatalf("%s: a write that claims nothing asked too", state)
		}
		reached = true
		if reply := merge(claim, `["state","standby"]`); reply.Code != 0 || !strings.Contains(string(store.docs["d1"]), "claimed_at") {
			t.Fatalf("%s: the claim of a reached standby: %+v, record %s", state, reply, store.docs["d1"])
		}
	}
}

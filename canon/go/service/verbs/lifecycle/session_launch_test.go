package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// putStore is a session store of records by key; any other call panics (the nil Store).
type putStore struct {
	Store
	docs map[string][]byte
}

func (p *putStore) Session(_ context.Context, key string) ([]byte, int64, bool, error) {
	doc, found := p.docs[key]
	return doc, 1, found, nil
}

func (p *putStore) PutSession(_ context.Context, key string, doc []byte, _ func([]byte) bool, _ ...lifecycle.BoxState) (int64, error) {
	p.docs[key] = doc
	return 1, nil
}

func (*putStore) IsRecordError(error) bool { return false }

// A flow's cold launch publishes its new run through _session put, not the core's up: that put marks the device's sessions used as
// up does, and a launch of an ended session's a-ID is refused before the record (and the boot after it) is written.
func TestAPutOfANewRunMarksItsSessionsUsed(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	store := &putStore{docs: map[string][]byte{}}
	h := &Session{Store: store, State: t.TempDir()}
	put := func(device, doc string, mark error) (marks []string, code int) {
		t.Helper()
		raw, merr := json.Marshal(map[string]string{"action": "put", "device": device, "doc": doc})
		if merr != nil {
			t.Fatal(merr)
		}
		args, derr := service.NativeDecoders(&cat)["_session"](raw)
		if derr != nil {
			t.Fatal(derr)
		}
		c := &service.Request{Args: args}
		c.SetUse(func(device, caller string) error {
			marks = append(marks, caller+":"+device)
			return mark
		})
		reply, herr := h.Handle(t.Context(), c)
		if herr != nil {
			t.Fatal(herr)
		}
		return marks, reply.Code
	}
	if marks, code := put("a-flow1", `{"id":"r1","state":"launching"}`, nil); code != 0 || fmt.Sprint(marks) != "[:a-flow1]" {
		t.Fatalf("the cold launch of a-flow1: marks %v, code %d", marks, code)
	}
	if marks, code := put("a-flow1", `{"id":"r1","state":"ready"}`, nil); code != 0 || len(marks) != 0 {
		t.Fatalf("a later write of the same run marked again: %v, code %d", marks, code)
	}
	if marks, code := put("a-flow1", `{"id":"r2","state":"launching"}`, nil); code != 0 || len(marks) != 1 {
		t.Fatalf("a relaunch (a new run) did not mark: %v, code %d", marks, code)
	}
	if marks, _ := put("@solo", `{"id":"s1"}`, nil); len(marks) != 0 {
		t.Fatalf("the solo record marked %v", marks)
	}
	ended := fmt.Errorf("%w: device a-gone2 is agent session gone2's", agentsession.ErrSessionEnded)
	if _, code := put("a-gone2", `{"id":"r3","state":"launching"}`, ended); code == 0 {
		t.Fatal("the launch of an ended session's a-gone2 was written")
	}
	if _, found := store.docs["a-gone2"]; found {
		t.Fatal("a refused launch's record was written")
	}
	// another failure to mark (a record that cannot be written) never refuses the runtime's own launch
	if _, code := put("b2", `{"id":"r4","state":"launching"}`, fmt.Errorf("read-only")); code != 0 {
		t.Fatalf("b2's launch refused for a session record that cannot be written: code %d", code)
	}
}

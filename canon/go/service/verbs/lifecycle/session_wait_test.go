package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"sync"
	"testing"
	"time"

	"frostline/schema"
)

// waitStore is one session record with a revision, and the signal the real store gives at each write.
type waitStore struct {
	Store
	changed chan struct{}
	state   string
	rev     int64
	reads   int
	mu      sync.Mutex
}

func (w *waitStore) Session(context.Context, string) ([]byte, int64, bool, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.reads++
	doc, err := json.Marshal(map[string]string{"id": "s1", "state": w.state})
	return doc, w.rev, true, err
}

func (w *waitStore) SessionsChanged(string) <-chan struct{} {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.changed
}

func (w *waitStore) write(state string) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.state, w.rev = state, w.rev+1
	close(w.changed)
	w.changed = make(chan struct{})
}

func (w *waitStore) looks() int {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.reads
}

func waitAnswer(t *testing.T, h *Session, doc string) (state string, rev int64) {
	t.Helper()
	action := "wait"
	out, err := h.run(t.Context(), action, "dev", &schema.InternalSessionArgs{Action: &action, Doc: &doc}, nil)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(out)
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Doc struct {
			State string `json:"state"`
		} `json:"doc"`
		Rev int64 `json:"rev"`
	}
	if err := json.Unmarshal(raw, &got); err != nil {
		t.Fatal(err)
	}
	return got.Doc.State, got.Rev
}

// A wait answers with the write it waited for, and looks at the record only when it may have changed.
func TestSessionWaitAnswersWithTheWrite(t *testing.T) {
	w := &waitStore{state: "first-ui", rev: 4, changed: make(chan struct{})}
	h := &Session{Store: w}
	go func() {
		for w.looks() == 0 {
			time.Sleep(time.Millisecond)
		}
		w.write("ready")
	}()
	if state, rev := waitAnswer(t, h, `{"rev":4,"ms":4000}`); state != "ready" || rev != 5 {
		t.Fatalf("answered %s at %d", state, rev)
	}
	if n := w.looks(); n != 2 {
		t.Fatalf("%d looks at the record for one change", n)
	}
}

// A caller that has not seen the newest revision gets it at once: a write between its read and its wait is not missed.
func TestSessionWaitOfAnOldRevisionAnswersAtOnce(t *testing.T) {
	w := &waitStore{state: "ready", rev: 9, changed: make(chan struct{})}
	if state, rev := waitAnswer(t, &Session{Store: w}, `{"rev":8,"ms":4000}`); state != "ready" || rev != 9 || w.looks() != 1 {
		t.Fatalf("answered %s at %d after %d looks", state, rev, w.looks())
	}
}

// With no write, the record as it stands is the answer once the caller's time is over.
func TestSessionWaitEndsWithItsTime(t *testing.T) {
	w := &waitStore{state: "launching", rev: 2, changed: make(chan struct{})}
	if state, rev := waitAnswer(t, &Session{Store: w}, `{"rev":2,"ms":20}`); state != "launching" || rev != 2 {
		t.Fatalf("answered %s at %d", state, rev)
	}
}

func TestSessionWaitRefusesWhatIsNoWait(t *testing.T) {
	h := &Session{Store: &waitStore{changed: make(chan struct{})}}
	for _, doc := range []string{"", "[]", `{"rev":1,"ms":-1}`} {
		action := "wait"
		if _, err := h.run(t.Context(), action, "dev", &schema.InternalSessionArgs{Action: &action, Doc: &doc}, nil); !errors.Is(err, errSessionUsage) {
			t.Fatalf("%q: %v", doc, err)
		}
	}
}

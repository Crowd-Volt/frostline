package hostfacts

import (
	"testing"
	"time"
)

// The reply is one an app gave (iOS 26.5, ParityLab's tab bar, 2026-12-22). A field of another JSON type than the core reads
// loses the node's whole answer, and the tap then watches the pixels without a word: rest was written as 1 once.
func TestTheHitTestsAnswerIsRead(t *testing.T) {
	hits, err := decodeHits([]byte(`{"status":"ok","hit_off":0,"run_ms":0.77,"n":6,"hits":{"12":{"rest":true,"hit":true,"hit_by":10,"held_ms":9},` +
		`"10":{"hit":true,"rest":false,"held_ms":0,"off":true},"7":{"hit":false,"hit_by_cls":"UIDimmingView"}},"queued_ms":0.2,"verb":"hitnodes"}`))
	if err != nil || len(hits) != 3 {
		t.Fatalf("read %d nodes: %v", len(hits), err)
	}
	if h := hits[12]; h.Hit == nil || !*h.Hit || h.By == nil || *h.By != 10 || h.Rest == nil || !*h.Rest || h.Held != 9*time.Millisecond || h.Off {
		t.Errorf("node 12: %+v", h)
	}
	if h := hits[10]; h.Rest == nil || *h.Rest || h.Held != 0 || !h.Off {
		t.Errorf("node 10: %+v", h)
	}
	if h := hits[7]; h.Hit == nil || *h.Hit || h.ByCls != "UIDimmingView" || h.Rest != nil {
		t.Errorf("node 7: %+v", h)
	}
	if _, err = decodeHits([]byte(`{"status":"stale"}`)); err == nil {
		t.Error("an answer about no read was taken")
	}
}

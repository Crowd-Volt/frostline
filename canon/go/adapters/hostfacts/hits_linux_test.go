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
	if hits[12].Press != nil {
		t.Errorf("an app without a ledger said something about a press: %+v", hits[12].Press)
	}
	if _, err = decodeHits([]byte(`{"status":"stale"}`)); err == nil {
		t.Error("an answer about no read was taken")
	}
}

// What the app says of the last finger, as the device wrote it. An answer that does not say which finger it means is none, and a reason
// beside "clear" wins.
func TestTheAppsWordOnTheLastPressIsRead(t *testing.T) {
	hits, err := decodeHits([]byte(`{"status":"ok","hits":{"1":{"hit":true,"rest":true,"held_ms":70,"press":{"clear":true,"x":201,"y":332.33,"down_ms":141.27}},` +
		`"2":{"hit":true,"press":{"clear":false,"why":"later","coming":"timer","x":1,"y":2,"down_ms":3}},"3":{"hit":true,"press":{"clear":true}},` +
		`"4":{"hit":true,"press":{"clear":true,"why":"page","x":1,"y":2,"down_ms":3}},` +
		`"5":{"hit":true,"press":{"clear":true,"page":true,"x":1,"y":2,"down_ms":3}}}}`))
	if err != nil || len(hits) != 5 {
		t.Fatalf("read %d nodes: %v", len(hits), err)
	}
	if p := hits[1].Press; p == nil || !p.Clear || p.X != 201 || p.Y != 332.33 || p.Down != 141270*time.Microsecond {
		t.Errorf("node 1: %+v", p)
	}
	if p := hits[2].Press; p == nil || p.Clear || p.Why != "later" || p.Coming != "timer" {
		t.Errorf("node 2: %+v", p)
	}
	if p := hits[3].Press; p != nil {
		t.Errorf("a press that names no finger was taken: %+v", p)
	}
	if p := hits[4].Press; p == nil || p.Clear || p.Page {
		t.Errorf("node 4: %+v", p)
	}
	if p := hits[5].Press; p == nil || p.Clear || !p.Page {
		t.Errorf("node 5: %+v", p)
	}
}

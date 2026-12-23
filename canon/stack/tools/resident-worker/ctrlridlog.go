package main

// The version-2 request-ID log (CTRL-SPEC.md, "Version 2", root ruling 17): which taps reached this server, per (epoch,
// generation), so a core that crashed between its intent and its outcome can tell "never sent" from "maybe injected"
// without a third fsync. In memory only: a new server is a new epoch.
//
// At-most-once (REVIEW-1422 H1, H2):
//   - an ID that arrived is never admissible again in its generation: the log never forgets an ID, it only drops old
//     receipts (ridMaxReceipts); when it holds ridMaxIDs IDs a new ID is refused `busy`, nothing sent;
//   - the generation only moves forward: an operation carrying an older generation than the log's is refused
//     `stale-session` and changes nothing, so a delayed call can never reset the log back and reopen its IDs.
// Receipts come from the guest-writable mailbox (the injector runs in the app): they are evidence, never proof of
// delivery (REVIEW-1422 H3), and are answered as `guest_receipt`.

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"strconv"
	"sync"
)

// Bounds (variables for tests): IDs held per generation (arrivals; a full log refuses new ones), receipts kept for the
// newest finished arrivals (older ones keep their ID, lose the receipt), and tombstones per generation.
var (
	ridMaxIDs      = 65536
	ridMaxReceipts = 4096
	ridMaxTombs    = 1024
)

type ridEntry struct {
	receipt  map[string]any // the injector's answer as the guest wrote it, or nil: none (yet, or dropped)
	inFlight bool
}

type ridLog struct {
	entries  map[string]*ridEntry
	tombs    map[string]struct{}
	boot     string   // this server's own epoch
	epoch    string   // the epoch now: boot, or one made from it once the app was replaced alone
	receipts []string // finished arrivals that still hold a receipt, oldest first
	mu       sync.Mutex
	gen      int
}

func newRidLog() *ridLog {
	var b [16]byte
	_, _ = rand.Read(b[:]) // never fails: since Go 1.24 crypto/rand crashes the program rather than return an error
	boot := hex.EncodeToString(b[:])
	return &ridLog{boot: boot, epoch: boot, entries: map[string]*ridEntry{}, tombs: map[string]struct{}{}}
}

// app gives the log a new epoch for the app that replaced the last one in the same generation (swaps: how many did), and
// starts it empty: a tap meant for the old app is then refused as one meant for another server is. The epoch is made from
// the server's own, so that the same app always gets the same one.
func (l *ridLog) app(swaps uint64) {
	l.mu.Lock()
	defer l.mu.Unlock()
	epoch := l.boot
	if swaps > 0 {
		sum := sha256.Sum256([]byte(l.boot + "/" + strconv.FormatUint(swaps, 10)))
		epoch = hex.EncodeToString(sum[:16])
	}
	if epoch != l.epoch {
		l.epoch, l.entries, l.tombs, l.receipts = epoch, map[string]*ridEntry{}, map[string]struct{}{}, nil
	}
}

// current is the epoch now.
func (l *ridLog) current() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.epoch
}

func staleGeneration(current int) *ctrlError {
	return cfail("stale-session", "the device generation changed; nothing was done", map[string]any{"generation": current})
}

// sync moves the log to gen: a newer generation starts empty, an older one is refused (the log never goes back). The
// caller holds mu.
func (l *ridLog) sync(gen int) error {
	switch {
	case gen < l.gen:
		return staleGeneration(l.gen)
	case gen > l.gen:
		l.gen, l.entries, l.tombs, l.receipts = gen, map[string]*ridEntry{}, map[string]struct{}{}, nil
	}
	return nil
}

// admit enters rid as in flight before its plan is written, or refuses with nothing sent: an older generation, a
// generation other than the caller's (want), tombstoned, duplicate, or a full log.
func (l *ridLog) admit(gen, want int, rid string) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if err := l.sync(gen); err != nil {
		return err
	}
	if want != l.gen {
		return staleGeneration(l.gen)
	}
	if _, ok := l.tombs[rid]; ok {
		return cfail("tombstoned", "this request was tombstoned after a core restart; nothing was sent", nil)
	}
	if e, ok := l.entries[rid]; ok {
		return cfail("duplicate", "this request already reached the device; nothing was sent again",
			map[string]any{"guest_receipt": receiptOrNil(e)})
	}
	if len(l.entries) >= ridMaxIDs {
		return cfail("busy", "relaunch the device: its input log is full; nothing was sent", nil)
	}
	l.entries[rid] = &ridEntry{inFlight: true}
	return nil
}

// finish records the end of rid's tap: receipt is the injector's answer as the guest wrote it, or nil when there is none
// (timeout, cancel, failure after the plan may have been written). Receipts beyond ridMaxReceipts are dropped oldest
// first; the IDs stay.
func (l *ridLog) finish(gen int, rid string, receipt map[string]any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if gen != l.gen {
		return // the generation moved on: its log is gone
	}
	e := l.entries[rid]
	if e == nil || !e.inFlight {
		return
	}
	e.inFlight, e.receipt = false, receipt
	if receipt == nil {
		return
	}
	l.receipts = append(l.receipts, rid)
	for len(l.receipts) > ridMaxReceipts {
		if old := l.entries[l.receipts[0]]; old != nil {
			old.receipt = nil
		}
		l.receipts = l.receipts[1:]
	}
}

// seen answers what this server knows of rid in gen.
func (l *ridLog) seen(gen int, rid string) (map[string]any, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if err := l.sync(gen); err != nil {
		return nil, err
	}
	return l.stateOf(rid), nil
}

// tombstone is seen's check-and-set for the caller's generation (want): rid not arrived becomes tombstoned (a later
// arrival is refused); an arrived rid answers seen.
func (l *ridLog) tombstone(gen, want int, rid string) (map[string]any, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if err := l.sync(gen); err != nil {
		return nil, err
	}
	if want != l.gen {
		return nil, staleGeneration(l.gen)
	}
	if _, ok := l.entries[rid]; !ok {
		if _, ok := l.tombs[rid]; !ok {
			if len(l.tombs) >= ridMaxTombs {
				return nil, cfail("busy", "the device tombstone set is full; nothing was recorded", nil)
			}
			l.tombs[rid] = struct{}{}
		}
	}
	return l.stateOf(rid), nil
}

// stateOf: the caller holds mu, at the right generation.
func (l *ridLog) stateOf(rid string) map[string]any {
	out := map[string]any{"epoch": l.epoch, "generation": l.gen, "guest_receipt": nil}
	switch e, ok := l.entries[rid]; {
	case ok:
		out["state"], out["guest_receipt"] = "seen", receiptOrNil(e)
	case l.hasTomb(rid):
		out["state"] = "tombstoned"
	default:
		out["state"] = "not_seen"
	}
	return out
}

func (l *ridLog) hasTomb(rid string) bool { _, ok := l.tombs[rid]; return ok }

func receiptOrNil(e *ridEntry) any {
	if e.receipt == nil {
		return nil
	}
	return e.receipt
}

// validRID: 1..64 of [A-Za-z0-9._:-].
func validRID(s string) bool {
	if len(s) == 0 || len(s) > 64 {
		return false
	}
	for _, c := range []byte(s) {
		if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '.' && c != '_' && c != ':' && c != '-' {
			return false
		}
	}
	return true
}

func validEpoch(s string) bool {
	if len(s) != 32 {
		return false
	}
	return isHex(s)
}

// Recovery outcomes of a pending version-2 intent (CTRL-SPEC.md, "seen"; root ruling 17 as amended).
const (
	settleOutcomeUnknown    = "OutcomeUnknown"
	settleServiceRestarting = "ServiceRestarting"
	settleStaleSession      = "StaleSession"
)

// ctrlSettle is the reference recovery settlement the core follows for a pending intent sent to (epoch, gen): seen is
// the device's answer to `seen` (nil: unreachable), tomb its answer to the `tombstone` sent after `not_seen` (nil: none
// sent or none answered). It never settles Delivered: a guest_receipt is the guest's word, evidence only.
func ctrlSettle(epoch string, gen int, seen, tomb map[string]any) string {
	if seen == nil || seen["epoch"] != epoch {
		return settleOutcomeUnknown // unreachable, or the server that might have seen it is gone
	}
	if g, ok := asInt(seen["generation"]); !ok || g != gen {
		return settleStaleSession
	}
	switch seen["state"] {
	case "tombstoned":
		return settleServiceRestarting
	case "not_seen":
		if tomb != nil && tomb["epoch"] == epoch && tomb["state"] == "tombstoned" {
			if g, ok := asInt(tomb["generation"]); ok && g == gen {
				return settleServiceRestarting // never sent, and now it never can be
			}
		}
	}
	return settleOutcomeUnknown // seen (receipt or not), or not_seen without a confirmed tombstone
}

func asInt(v any) (int, bool) {
	switch n := v.(type) {
	case int:
		return n, true
	case float64:
		return int(n), n == float64(int(n))
	}
	return 0, false
}

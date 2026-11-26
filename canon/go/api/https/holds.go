package https

import (
	"errors"
	"hash"
	"sync"
	"time"
)

// A member's tokens do not share one blob store (REVIEW-1671 finding 1). serve keeps, per credential (token name and
// grant.Key, a digest prefix of its secret), the blobs that credential may use: the ones it uploaded (proving it held the
// bytes), and the parked outputs its calls were announced. A blob is a call's input slot, a HEAD "committed" or a
// GET /v2/out answer only for a credential that holds it; for any other it is as good as unknown, so nothing leaks its
// existence. An announced output is also fetchable through /v2/out; an uploaded input is not.
//
// An entry is live while a call that announced it runs (refs) and until its expiry, Limits.ParkTTL after the last such call
// ended or the last upload progress. The table is memory only: a restart loses it, and clients upload again. It holds at most
// holdsCap live entries, and holdsPerToken for one credential; a full table refuses the new entry (errHoldsFull) and never
// evicts a live one. Only an expired entry is ever dropped.
const (
	holdsCap      = 32768
	holdsPerToken = 12288 // a bundle of the core's 10,000 blob entries fits one token
)

// errHoldsFull is a refusal to track one more blob for a credential.
var errHoldsFull = errors.New("https: serve is holding as many blobs as it may for this token")

type holdKey struct {
	name TokenName
	key  uint64
	sha  Digest
}

type hold struct {
	until time.Time
	proof *proof
	refs  int // calls running that were announced this output
	// writers counts this credential's first-byte writes in flight; landed is set once a write of this credential was
	// accepted. A refused first write gives the reservation back only while neither holds (see endFirstWrite).
	writers int
	out     bool // announced: fetchable through /v2/out
	usable  bool // the credential may name it as an input slot, and HEAD may say committed
	partial bool // the credential's own upload of it is in the core (every byte of it came from this credential)
	landed  bool
}

// proof is a re-upload of a blob the core already holds, by a credential that does not: its chunks are hashed and
// discarded, and the credential holds the blob only once all of it hashed to the digest.
type proof struct {
	h     hash.Hash
	mu    sync.Mutex // one chunk at a time
	off   int64
	total int64
}

func (e *hold) live(now time.Time) bool { return e.refs > 0 || now.Before(e.until) }

// entry returns the credential's entry for d, creating it when there is room. The caller holds s.mu.
func (s *Server) entry(grant Grant, d Digest) (*hold, error) {
	k := holdKey{name: grant.Name, key: grant.Key, sha: d}
	now := s.now()
	if e := s.holds[k]; e != nil {
		if e.live(now) {
			return e, nil
		}
		s.drop(k) // expired: start again
	}
	tk := tokenKey{grant.Name, grant.Key}
	if len(s.holds) >= holdsCap || s.perToken[tk] >= holdsPerToken {
		s.sweep(now) // an expired entry is the only kind ever dropped
		if len(s.holds) >= holdsCap || s.perToken[tk] >= holdsPerToken {
			return nil, errHoldsFull
		}
	}
	e := &hold{}
	s.holds[k] = e
	s.perToken[tk]++
	return e, nil
}

type tokenKey struct {
	name TokenName
	key  uint64
}

func (s *Server) drop(k holdKey) {
	delete(s.holds, k)
	tk := tokenKey{k.name, k.key}
	if s.perToken[tk]--; s.perToken[tk] <= 0 {
		delete(s.perToken, tk)
	}
}

// sweep drops every expired entry. The caller holds s.mu.
func (s *Server) sweep(now time.Time) {
	for k, e := range s.holds {
		if !e.live(now) {
			s.drop(k)
		}
	}
}

func (s *Server) lookup(grant Grant, d Digest) *hold {
	e := s.holds[holdKey{name: grant.Name, key: grant.Key, sha: d}]
	if e == nil || !e.live(s.now()) {
		return nil
	}
	return e
}

// announce records that grant was sent a parked output; the entry lives until every call that announced it has ended.
func (s *Server) announce(grant Grant, d Digest) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, err := s.entry(grant, d)
	if err != nil {
		return err
	}
	e.refs++
	e.out, e.usable = true, true
	return nil
}

// endAnnounced ends one call's hold on each output it announced. The clock starts when the last call holding one ends.
func (s *Server) endAnnounced(grant Grant, ds []Digest) {
	until := s.now().Add(s.cfg.Limits.ParkTTL)
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, d := range ds {
		e := s.holds[holdKey{name: grant.Name, key: grant.Key, sha: d}]
		if e == nil || e.refs == 0 {
			continue
		}
		if e.refs--; e.refs == 0 && until.After(e.until) {
			e.until = until
		}
	}
}

// announced reports whether grant was sent d as a parked output and the announcement is live.
func (s *Server) announced(grant Grant, d Digest) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	e := s.lookup(grant, d)
	return e != nil && e.out
}

// usable reports whether grant may use d as an input: it uploaded it or was announced it, and the entry is live.
func (s *Server) usable(grant Grant, d Digest) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	e := s.lookup(grant, d)
	return e != nil && e.usable
}

// uploadState is what a credential holds of a blob it is uploading.
type uploadState struct {
	off, total int64
	usable     bool
	partial    bool
	proving    bool
}

func (s *Server) uploadState(grant Grant, d Digest) uploadState {
	s.mu.Lock()
	defer s.mu.Unlock()
	e := s.lookup(grant, d)
	if e == nil {
		return uploadState{}
	}
	st := uploadState{usable: e.usable, partial: e.partial}
	if e.proof != nil {
		st.proving, st.off, st.total = true, e.proof.off, e.proof.total
	}
	return st
}

// markUpload records progress of the credential's own upload: partial while bytes are in the core, usable once it committed.
func (s *Server) markUpload(grant Grant, d Digest, committed bool) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, err := s.entry(grant, d)
	if err != nil {
		return err
	}
	e.partial = !committed
	e.landed = true
	e.usable = e.usable || committed
	if until := s.now().Add(s.cfg.Limits.ParkTTL); until.After(e.until) {
		e.until = until
	}
	return nil
}

// reserveUpload makes room for a credential's new upload before the first byte is written.
func (s *Server) reserveUpload(grant Grant, d Digest) error {
	if err := s.markUpload(grant, d, false); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.lookup(grant, d); e != nil {
		e.landed = false // markUpload counts a reservation as nothing accepted yet
		e.writers++
	}
	return nil
}

// endFirstWrite ends a first-byte write of the credential. When the core refused it (refused), the credential holds nothing
// of the blob unless one of its own writes already landed or is still in flight: then the reservation goes back, and the
// credential can neither read another upload's progress nor append to it. It reports whether the reservation was released.
func (s *Server) endFirstWrite(grant Grant, d Digest, refused bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	k := holdKey{name: grant.Name, key: grant.Key, sha: d}
	e := s.holds[k]
	if e == nil {
		return false
	}
	if e.writers > 0 {
		e.writers--
	}
	if !refused || e.landed || e.writers > 0 {
		return false
	}
	e.partial = false
	if !e.usable && !e.out && e.refs == 0 && e.proof == nil {
		s.drop(k)
	}
	return true
}

// bind records a blob the core made for grant (an assembled bundle): usable from now for one TTL.
func (s *Server) bind(grant Grant, d Digest) {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, err := s.entry(grant, d)
	if err != nil {
		return // the table is full: the blob stays unusable to this token and the client's next call says so
	}
	e.usable = true
	if until := s.now().Add(s.cfg.Limits.ParkTTL); until.After(e.until) {
		e.until = until
	}
}

// restore turns the journal's pending uploads back into partial holds, each for one TTL from when it was begun. An entry the
// core has since reaped is harmless: a resume of it is refused blob_range and the client starts again from byte 0.
func (s *Server) restore() {
	if s.cfg.Journal == nil {
		return
	}
	now := s.now()
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, p := range s.cfg.Journal.Pending() {
		until := p.At.Add(s.cfg.Limits.ParkTTL)
		if !now.Before(until) || p.Total <= 0 || p.Name == "" || p.At.After(now) {
			continue
		}
		e, err := s.entry(Grant{Name: p.Name, Key: p.Key}, p.Sha)
		if err != nil {
			return // full: the rest start again
		}
		e.partial = true
		e.until = until
	}
}

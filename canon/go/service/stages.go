package service

import (
	"maps"
	"sync"
	"time"

	tapservice "frostline/service/tap"
)

// Stages is where one call's time went, in nanoseconds by stage name. The pipeline sets admit (the call frame to the
// handler's start), handler and record; a handler adds finer ones of its own with Add and Lap. The zero value is ready, and a
// nil *Stages (a request a test built by hand) records nothing.
type Stages struct {
	mark time.Time
	ns   map[string]int64
	mu   sync.Mutex
}

// Add adds d to the named stage.
func (s *Stages) Add(name string, d time.Duration) {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ns == nil {
		s.ns = map[string]int64{}
	}
	s.ns[name] += d.Nanoseconds()
}

// Mark starts the next Lap now.
func (s *Stages) Mark() {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.mark = time.Now()
}

// Lap adds the time since the last Mark or Lap (the handler's start for the first) to the named stage.
func (s *Stages) Lap(name string) {
	if s == nil {
		return
	}
	now := time.Now()
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ns == nil {
		s.ns = map[string]int64{}
	}
	if !s.mark.IsZero() { // no Mark yet (a handler called by hand): the stage exists with nothing in it
		s.ns[name] += now.Sub(s.mark).Nanoseconds()
	} else {
		s.ns[name] += 0
	}
	s.mark = now
}

// Snapshot is the stages so far (a copy).
func (s *Stages) Snapshot() map[string]int64 {
	if s == nil {
		return nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return maps.Clone(s.ns)
}

// AddRun adds a journaled run's own stages: ready, inject, settle and journal.
func (s *Stages) AddRun(run *tapservice.Stages) {
	if s == nil {
		return
	}
	s.Add("ready", time.Duration(run.Ready))
	s.Add("inject", time.Duration(run.Inject))
	s.Add("settle", time.Duration(run.Settle))
	s.Add("journal", time.Duration(run.Journal))
}

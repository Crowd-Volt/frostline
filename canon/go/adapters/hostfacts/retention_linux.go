package hostfacts

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"sync"
	"time"

	"frostline/ports"
)

// The records' retention pass (frostline_gc.auto) writes its stamp, and the core reads it to decide whether a launch starts one.
const (
	retentionStamp     = "gc-auto.json"    // frostline_gc.AUTO_STAMP, in the state folder
	retentionEvery     = 600 * time.Second // frostline_gc.AUTO_EVERY_S
	retentionMoreEvery = 60 * time.Second  // frostline_gc.AUTO_MORE_EVERY_S: after a pass that stopped with work left
	retentionStampMax  = 1 << 20           // the stamp holds its last pass's report, lists of spills included

	// The pass reads the entry of every record, most of them from the disk, and nobody waits for it. Scripts and agents end a phone and
	// start the next at once. MEASURED 12-23, a machine with 1,380 records and a slow disk, one start: the pass a `down` had begun made
	// 22,621 reads beside it, more than any other program.
	tidyPause  = time.Minute      // since the last launch or stop: a phone that has just started is also being used for the first time
	tidyLatest = 15 * time.Minute // with phones coming and going all the time it runs all the same
	// Both waits are in memory, and a CI machine's core may live ten minutes at a time. So the last pass's stamp counts too:
	tidyOverdue     = 24 * time.Hour // since the last pass
	tidyMoreOverdue = time.Hour      // since one that left work
)

// tidyAsk is what tidyUp knows of the launches and stops since the last pass: the caller of the latest, when the first and the latest were.
type tidyAsk struct {
	first, last time.Time
	as          ports.RunAs
	mu          sync.Mutex
}

// askTidy notes that a launch or a stop of as may have left records to clear away. A caller who wants no pass takes back nobody else's.
func (s *Stopper) askTidy(as ports.RunAs) {
	if as.Env["FROSTLINE_GC_AUTO"] == "0" {
		return
	}
	now := s.now()
	s.tidy.mu.Lock()
	defer s.tidy.mu.Unlock()
	if s.tidy.first.IsZero() {
		s.tidy.first = now
	}
	s.tidy.as, s.tidy.last = ports.RunAs{Env: as.Env}, now // no device: the pass runs as the caller, with the caller's environment
}

// tidyUp starts the records' retention pass that was asked for once it is due (retentionDue) and no phone starts beside it.
func (s *Stopper) tidyUp(ctx context.Context) {
	s.tidy.mu.Lock()
	as, first, last := s.tidy.as, s.tidy.first, s.tidy.last
	s.tidy.mu.Unlock()
	now := s.now()
	if first.IsZero() || !retentionDue(s.State, as.Env, now) {
		return
	}
	if now.Sub(first) < tidyLatest && !retentionOverdue(s.State, now) {
		if now.Sub(last) < tidyPause {
			return
		}
		if starting, err := s.Records.Starting(ctx); err != nil || starting {
			return // the next minute asks again
		}
	}
	if s.StartJob(ctx, as, ports.JobRetention) {
		s.tidy.mu.Lock()
		s.tidy.first = time.Time{}
		s.tidy.mu.Unlock()
	}
}

// retentionDue is frostline_gc.auto's own wait, read from the pass's stamp: due when no pass ran (or its stamp does not read), when
// the last one is older than its wait, or when the clock went back. FROSTLINE_GC_AUTO=0, the caller's or the core's, turns it off.
// The pass checks the same stamp again itself, so a start this judges wrongly ends at once.
func retentionDue(state string, env map[string]string, now time.Time) bool {
	if env["FROSTLINE_GC_AUTO"] == "0" || os.Getenv("FROSTLINE_GC_AUTO") == "0" {
		return false
	}
	last, more, ran := lastRetention(state)
	wait := retentionEvery
	if more {
		wait = retentionMoreEvery
	}
	since := now.Sub(last)
	return !ran || since < 0 || since >= wait
}

// retentionOverdue is whether no pass ran for a day, or for an hour after one that left work: then it waits for no quiet minute.
func retentionOverdue(state string, now time.Time) bool {
	last, more, ran := lastRetention(state)
	wait := tidyOverdue
	if more {
		wait = tidyMoreOverdue
	}
	return !ran || now.Sub(last) >= wait
}

// lastRetention is when the last pass began and whether it left work, from its stamp; ran is false without a stamp that reads.
func lastRetention(state string) (last time.Time, more, ran bool) {
	var stamp struct {
		T    float64 `json:"t"`
		More bool    `json:"more"`
	}
	b, err := readOwnFile(filepath.Join(state, retentionStamp), uint32(os.Getuid()), retentionStampMax) //nolint:gosec // the core runs as the account
	if err != nil || json.Unmarshal(b, &stamp) != nil {
		return time.Time{}, false, false
	}
	return time.Unix(0, int64(stamp.T*float64(time.Second))), stamp.More, true
}

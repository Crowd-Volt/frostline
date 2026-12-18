package typecheck

import (
	"context"
	"math"
	"time"
)

// Stages times the parts of one check (the catalog, the checker's place, the folder, the pin, the compiler's process), for the
// run journal: what a new script's execute spends before its first line. A nil *Stages times nothing.
type Stages struct {
	took  map[string]time.Duration
	names []string
}

// Since adds the time since start to the stage name.
func (s *Stages) Since(name string, start time.Time) {
	if s == nil {
		return
	}
	if s.took == nil {
		s.took = map[string]time.Duration{}
	}
	if _, seen := s.took[name]; !seen {
		s.names = append(s.names, name)
	}
	s.took[name] += time.Since(start)
}

// MS is each stage's time in ms, to 0.1 ms; nil when nothing was timed.
func (s *Stages) MS() map[string]float64 {
	if s == nil || len(s.names) == 0 {
		return nil
	}
	out := make(map[string]float64, len(s.names))
	for _, name := range s.names {
		out[name] = math.Round(float64(s.took[name])/1e5) / 10
	}
	return out
}

type stagesKey struct{}

// WithStages is ctx carrying stages, which a check and its compiler add to.
func WithStages(ctx context.Context, stages *Stages) context.Context {
	return context.WithValue(ctx, stagesKey{}, stages)
}

// StagesOf is the stages ctx carries, or nil.
func StagesOf(ctx context.Context) *Stages {
	stages, _ := ctx.Value(stagesKey{}).(*Stages)
	return stages
}

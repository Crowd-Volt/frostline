package agentdevice

import (
	"crypto/rand"
	"encoding/hex"
	"sync"
	"time"
)

// Artifact limits (SEC MED-4): screenshots stay in memory, one-shot, and are dropped oldest first.
const (
	maxArtifact      = 8 << 20
	maxArtifactTotal = 32 << 20
	artifactTTL      = 15 * time.Minute
)

// artifactStore holds this launch's screenshots by 128-bit random id. Nothing is written to disk and no id names a file.
type artifactStore struct {
	now   func() time.Time
	items map[string]*artifact
	order []string
	total int
	mu    sync.Mutex
}

type artifact struct {
	created time.Time
	data    []byte
}

func newArtifactStore(now func() time.Time) *artifactStore {
	return &artifactStore{now: now, items: map[string]*artifact{}}
}

// put keeps data and returns its id; false when it is over the per-artifact cap.
func (s *artifactStore) put(data []byte) (string, bool) {
	if len(data) == 0 || len(data) > maxArtifact {
		return "", false
	}
	var raw [16]byte
	_, _ = rand.Read(raw[:])
	id := hex.EncodeToString(raw[:])
	s.mu.Lock()
	defer s.mu.Unlock()
	s.expire()
	for s.total+len(data) > maxArtifactTotal && len(s.order) > 0 {
		s.drop(s.order[0])
	}
	s.items[id] = &artifact{created: s.now(), data: data}
	s.order = append(s.order, id)
	s.total += len(data)
	return id, true
}

// take returns and forgets the artifact: a second fetch of the same id is not found.
func (s *artifactStore) take(id string) ([]byte, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.expire()
	a, ok := s.items[id]
	if !ok {
		return nil, false
	}
	s.drop(id)
	return a.data, true
}

func (s *artifactStore) expire() {
	for len(s.order) > 0 {
		a := s.items[s.order[0]]
		if a != nil && s.now().Sub(a.created) < artifactTTL {
			return
		}
		s.drop(s.order[0])
	}
}

func (s *artifactStore) drop(id string) {
	if a, ok := s.items[id]; ok {
		s.total -= len(a.data)
		delete(s.items, id)
	}
	for i, v := range s.order {
		if v == id {
			s.order = append(s.order[:i], s.order[i+1:]...)
			break
		}
	}
}

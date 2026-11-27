package remote

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
)

// originFile records which box the installed front came from. It lives beside the contexts, outside the *.json names that
// are contexts.
const originFile = "update-origin"

// Origin is the box the one front on this machine came from (REVIEW-1690 B1). Every context runs that front, so only the
// box that put it there may replace it on its own: a call to any other box that answers "update required" keeps the ordinary
// refusal. Seq is the highest manifest sequence number installed from that box; Pinned turns self-update off after a rollback
// until the next explicit `frostline update`.
type Origin struct {
	Core    string `json:"core"`
	Context string `json:"context"`
	Seq     uint64 `json:"seq"`
	Pinned  bool   `json:"pinned,omitempty"`
}

// Origin returns the recorded origin; ok is false when none was recorded.
func (s *Store) Origin() (o Origin, ok bool, err error) {
	data, err := s.read(originFile)
	if errors.Is(err, fs.ErrNotExist) {
		return Origin{}, false, nil
	}
	if err != nil {
		return Origin{}, false, err
	}
	if err = json.Unmarshal(data, &o); err != nil || !ValidCoreKey(o.Core) {
		return Origin{}, false, fmt.Errorf("%w: %s is damaged; log in again with a new invite", ErrContext, originFile)
	}
	return o, true, nil
}

// SetOrigin records o.
func (s *Store) SetOrigin(o *Origin) error {
	if !ValidCoreKey(o.Core) {
		return fmt.Errorf("%w: an origin needs a core key", ErrContext)
	}
	data, err := json.Marshal(o)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	return s.write(originFile, data)
}

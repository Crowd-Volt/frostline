package run

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"sync"

	"frostline/codemode/typecheck"
)

// maxChecked bounds a session's cache of check answers.
const maxChecked = 256

// Checked caches a session's type check answers by what the check reads: the language, the script, the run's device and the
// device names it is held to. The same script checked again (an agent's retry, a saved check) costs no compiler start.
type Checked struct {
	answers map[[32]byte][]byte
	check   func(context.Context, *typecheck.Request) ([]byte, error)
	mu      sync.Mutex
}

// NewChecked caches the answers of check.
func NewChecked(check func(context.Context, *typecheck.Request) ([]byte, error)) *Checked {
	return &Checked{check: check, answers: map[[32]byte][]byte{}}
}

// Answer is the check's answer for request, from the cache when the same request was answered before. A check that failed is
// not kept: the next run asks again.
func (c *Checked) Answer(ctx context.Context, request *typecheck.Request) ([]byte, error) {
	answer, _, err := c.Ask(ctx, request)
	return answer, err
}

// Ask is Answer, and whether this call ran the check (false: the answer came from the cache, and its stages_ms are another run's).
func (c *Checked) Ask(ctx context.Context, request *typecheck.Request) (answer []byte, fresh bool, err error) {
	key, err := json.Marshal(request)
	if err != nil {
		return nil, false, err
	}
	sum := sha256.Sum256(key)
	c.mu.Lock()
	answer, ok := c.answers[sum]
	c.mu.Unlock()
	if ok {
		return answer, false, nil
	}
	answer, err = c.check(ctx, request)
	if err != nil {
		return nil, false, err
	}
	c.mu.Lock()
	if len(c.answers) >= maxChecked {
		clear(c.answers)
	}
	c.answers[sum] = answer
	c.mu.Unlock()
	return answer, true, nil
}

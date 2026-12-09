package https

import (
	"net/http"
	"strings"
	"time"
)

// Refusals inside guard (REVIEW-1671 nit 7). A request refused before its route runs (not HTTP/2, a stale client, a request
// limit, a bad or revoked token) used to leave no audit line, so a token guesser or a runaway client was invisible. Each
// kind of refusal now writes one line, but a flood must not rotate the real lines out of the bounded log: after a line, the
// same (token, route, kind) is only counted for refusalWindow, and the window's end writes one more line whose repeats
// field says how many followed. A token name is known only when the token authenticated; anything else is "-".
const (
	// refusalKeys bounds the keys tracked at once (and so the timers). A new key past it is folded into the "-" token's.
	refusalKeys = 64
	// unknownToken names a refusal whose token did not authenticate.
	unknownToken TokenName = "-"
	// defaultRefusalWindow is Limits.RefusalWindow when it is zero.
	defaultRefusalWindow = 10 * time.Second
)

type refusalKey struct {
	token TokenName
	route string
	kind  Kind
}

// outcome is the audit outcome a key's lines carry.
func (k refusalKey) outcome() string { return "refused:" + string(k.kind) }

// refusalWindow is one key's open window: the first line was written at `at`, and `repeats` refusals since were counted.
type refusalWindow struct {
	at      time.Time
	repeats int
}

// routeLabel is the audit name of a request's route: a fixed set, never the request's own text.
func routeLabel(r *http.Request) string {
	switch {
	case r.URL.Path == "/v2/call":
		return "call"
	case r.URL.Path == "/v2/enroll":
		return "enroll"
	case strings.HasPrefix(r.URL.Path, "/v2/blob/") && r.Method == http.MethodHead:
		return "blob_head"
	case strings.HasPrefix(r.URL.Path, "/v2/blob/"):
		return "blob_put"
	case strings.HasPrefix(r.URL.Path, "/v2/out/"):
		return "out"
	case strings.HasPrefix(r.URL.Path, "/i/"):
		return "invite" // never the path: it holds the code
	}
	return "other"
}

// noteRefusal audits a refusal guard is about to send. token is the zero name when the request did not authenticate.
func (s *Server) noteRefusal(r *http.Request, token TokenName, kind Kind) {
	if s.cfg.Audit == nil {
		return
	}
	if token == "" {
		token = unknownToken
	}
	s.noteKey(refusalKey{token: token, route: routeLabel(r), kind: kind})
}

func (s *Server) noteKey(key refusalKey) {
	now := s.now()
	s.mu.Lock()
	if w := s.refusalWindows[key]; w != nil {
		w.repeats++
		s.mu.Unlock()
		return
	}
	if len(s.refusalWindows) >= refusalKeys {
		key.token = unknownToken
		if w := s.refusalWindows[key]; w != nil {
			w.repeats++
			s.mu.Unlock()
			return
		}
	}
	if s.refusalWindows == nil {
		s.refusalWindows = make(map[refusalKey]*refusalWindow)
	}
	s.refusalWindows[key] = &refusalWindow{at: now}
	s.mu.Unlock()
	s.cfg.Audit.Record(&Event{At: now, Token: key.token, Route: key.route, Outcome: key.outcome()})
	time.AfterFunc(s.cfg.Limits.RefusalWindow, func() { s.closeRefusalWindow(key) })
}

// closeRefusalWindow ends a key's window and, if refusals were counted in it, writes the summary line.
func (s *Server) closeRefusalWindow(key refusalKey) {
	s.mu.Lock()
	w := s.refusalWindows[key]
	delete(s.refusalWindows, key)
	s.mu.Unlock()
	if w == nil || w.repeats == 0 {
		return
	}
	s.cfg.Audit.Record(&Event{At: w.at, Token: key.token, Route: key.route, Outcome: key.outcome(), Repeats: w.repeats})
}

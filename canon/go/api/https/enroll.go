package https

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/netip"
	"time"
)

// Enrollment is what a redeemed invite gives the new laptop: a fresh bearer token and what it may do.
type Enrollment struct {
	Token   string   `json:"token"`
	Name    string   `json:"name"`
	Scopes  []string `json:"scopes"`
	Expires int64    `json:"expires"`
}

// Enroller redeems an invite code on behalf of the member this serve runs as and issues the credential. Only
// ErrEnrollCode means the code was refused; any other error is the box's failure, not the caller's.
type Enroller interface {
	Enroll(ctx context.Context, code string) (Enrollment, error)
}

// ErrEnrollCode is a code that is unknown, expired, used, or minted for another account: one answer for all four.
var ErrEnrollCode = errors.New("https: the invite is not valid")

const (
	enrollBodyMax = 1 << 10
	// enrollTimeout bounds one redemption. It is under the 10 s a connection may go without authenticating, and an enrolling
	// connection is also taken out of that count while it runs, so a spent code always returns its token (B3).
	enrollTimeout = 8 * time.Second
	// enrollSlots is how many enrollments run at once, apart from the request slots; enrollBodyWithin is how long a client
	// has to send its small body.
	enrollSlots      = 4
	enrollBodyWithin = 2 * time.Second
	// enrollIPFailures and enrollTotalFailures are the refused codes one source address, and every address together, may
	// send per enrollWindow before /v2/enroll stops answering them. A code is 128 random bits, so this limit is not what
	// protects it: it keeps a flood from costing the core a store write per request and from filling the audit log.
	enrollIPFailures    = 5
	enrollTotalFailures = 40
	enrollWindow        = 10 * time.Minute
	enrollTracked       = 512
)

// enrollGate counts redemption attempts per source address in a sliding window, and how many are running.
type enrollGate struct {
	byIP  map[netip.Addr][]time.Time
	total []time.Time
	busy  int
}

func prune(ts []time.Time, now time.Time) []time.Time {
	var kept []time.Time
	for _, t := range ts {
		if now.Sub(t) < enrollWindow {
			kept = append(kept, t)
		}
	}
	return kept
}

// enrollBlocked reports whether a new attempt from this source would be refused: the source has used its attempts, or the
// box has used its total and this source has already had some (a source's first attempt is never refused for the others'
// sake, so one peer's burst cannot keep every invitee out). It does not count. Callers that go on to run an attempt use
// enrollReserve, which checks and counts under one lock.
func (s *Server) enrollBlocked(ip netip.Addr, now time.Time) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.enroll.blockedLocked(ip, now)
}

func (g *enrollGate) blockedLocked(ip netip.Addr, now time.Time) bool {
	g.total = prune(g.total, now)
	ts := prune(g.byIP[ip], now)
	if len(ts) == 0 {
		delete(g.byIP, ip)
	} else {
		g.byIP[ip] = ts
	}
	return len(ts) >= enrollIPFailures || (len(ts) > 0 && len(g.total) >= enrollTotalFailures)
}

// enrollReserve checks the limits and counts one attempt for ip in the same critical section, so a burst of parallel
// requests cannot all pass the check before any is counted (REVIEW-1684b B2). A source the table cannot track is refused.
// enrollRefund gives an attempt back when it was not the caller's failure (a code that redeemed, or the box's own fault).
func (s *Server) enrollReserve(ip netip.Addr, now time.Time) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	g := &s.enroll
	if g.blockedLocked(ip, now) {
		return false
	}
	if g.byIP == nil {
		g.byIP = make(map[netip.Addr][]time.Time)
	}
	if _, known := g.byIP[ip]; !known && len(g.byIP) >= enrollTracked {
		for k, ts := range g.byIP { // forget one quiet address
			if len(prune(ts, now)) == 0 {
				delete(g.byIP, k)
				break
			}
		}
		if len(g.byIP) >= enrollTracked {
			return false
		}
	}
	g.byIP[ip] = append(g.byIP[ip], now)
	g.total = append(g.total, now)
	return true
}

func (s *Server) enrollRefund(ip netip.Addr) {
	s.mu.Lock()
	defer s.mu.Unlock()
	g := &s.enroll
	if ts := g.byIP[ip]; len(ts) > 0 {
		g.byIP[ip] = ts[:len(ts)-1]
	}
	if len(g.total) > 0 {
		g.total = g.total[:len(g.total)-1]
	}
}

// enrollSlot takes one of the enrollSlots places an enrollment may run in: enrollment never holds the shared request slots,
// so a flood of invites cannot make authenticated requests fail with "at its request limit".
func (s *Server) enrollSlot() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.enroll.busy >= enrollSlots {
		return false
	}
	s.enroll.busy++
	return true
}

func (s *Server) enrollSlotDone() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.enroll.busy--
}

func (s *Server) auditEnroll(outcome string, name string) {
	if s.cfg.Audit != nil {
		s.cfg.Audit.Record(&Event{At: s.now(), Token: TokenName(name), Route: "enroll", Outcome: outcome})
	}
}

// enroll is POST /v2/enroll {"code": "..."}: the one route that needs no token. The code is the credential. It answers
// 200 with an Enrollment, 401 for any refused code (nothing says which way it was wrong), 429 once the source's failures
// are used up, 503 when the box could not decide.
func (s *Server) enrollRoute(w http.ResponseWriter, r *http.Request) {
	if r.ProtoMajor != 2 {
		refuse(w, KindProtocol, "HTTP/2 is required")
		return
	}
	if !s.enrollSlot() {
		s.noteRefusal(r, "", KindLimit)
		refuse(w, KindLimit, "enrollment is busy; try again in a moment")
		return
	}
	defer s.enrollSlotDone()
	ip, now := sourceKey(r.RemoteAddr), s.now()
	if !s.enrollReserve(ip, now) {
		s.noteRefusal(r, "", KindLimit)
		refuse(w, KindLimit, "too many refused invites; try again later")
		return
	}
	_ = http.NewResponseController(w).SetReadDeadline(time.Now().Add(enrollBodyWithin))
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, enrollBodyMax))
	var in struct {
		Code string `json:"code"`
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.DisallowUnknownFields()
	if err != nil || dec.Decode(&in) != nil || dec.More() || in.Code == "" {
		refuse(w, KindProtocol, `send {"code": "..."}`)
		return
	}
	// From here the redemption must finish and its token must be sent: the connection leaves the pre-auth count (whose
	// deadline and eviction would cut it) and the Enroller runs on a context the request's cancelation cannot reach.
	s.markAuthed(r.Context())
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), enrollTimeout)
	defer cancel()
	got, err := s.cfg.Enroller.Enroll(ctx, in.Code)
	switch {
	case errors.Is(err, ErrEnrollCode):
		s.noteRefusal(r, "", KindAuth)
		refuse(w, KindAuth, "this invite is not valid (it may be used, expired or for another account)")
		return
	case err != nil:
		s.enrollRefund(ip) // the box's failure, not the caller's
		s.cfg.Log.ErrorContext(r.Context(), "enroll failed", "err", err)
		s.auditEnroll("failed", "-")
		refuse(w, KindUnavailable, "the box could not redeem the invite; try again")
		return
	}
	s.enrollRefund(ip)
	s.auditEnroll("enrolled", got.Name)
	out, _ := json.Marshal(got) //nolint:errchkjson // a struct of strings and numbers
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(out)
}

// Enroll redeems an invite code at the box this client is pinned to. It needs no token; the code is the credential. The
// answer is the new token and what it may do. A refused code is a RemoteError of kind auth, whatever way it was wrong.
func (c *Client) Enroll(ctx context.Context, code string) (Enrollment, error) {
	body, err := json.Marshal(map[string]string{"code": code})
	if err != nil {
		return Enrollment{}, fmt.Errorf("https: %w", err)
	}
	req, err := c.request(ctx, http.MethodPost, "/v2/enroll", bytes.NewReader(body))
	if err != nil {
		return Enrollment{}, err
	}
	req.Header.Del("Authorization")
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return Enrollment{}, fmt.Errorf("https: enroll: %w", err)
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return Enrollment{}, refused(resp)
	}
	var out Enrollment
	if err = json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&out); err != nil || out.Token == "" {
		return Enrollment{}, &RemoteError{Kind: KindUnavailable, Status: resp.StatusCode, Message: "unreadable enrollment answer"}
	}
	return out, nil
}

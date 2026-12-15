package https

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"time"

	"frostline/api/invitecode"
	"frostline/api/signedmanifest"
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
	// Check says whether Enroll would accept code now and spends nothing: an unused invite also opens the installer and the
	// client downloads, so a laptop has and has verified its client before the invite is used. A live code's answer carries
	// the anchors the installer is written with.
	Check(ctx context.Context, code string) (InviteAnchors, error)
	Enroll(ctx context.Context, code string) (Enrollment, error)
}

// InviteAnchors is what the member's core vouches for about this box when it checks a live code (see signedmanifest.Anchors).
type InviteAnchors = signedmanifest.Anchors

// inviteScheme is the Authorization scheme of a request that shows an unused invite code instead of a token. Only the
// client routes take it (guardClient).
const inviteScheme = "Invite "

// inviteGrant names an invite holder in the limits and the audit log. It holds no scope.
const inviteGrant = TokenName("invite")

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
	// enrollIPFailures and enrollTotalFailures are the refused codes one source, and every source together, may send per
	// enrollWindow before /v2/enroll, /i/CODE and the invite downloads stop answering them (one gate for the three). This
	// limit IS what protects a code: it is 40 bits (invitecode), so the budget matters. One source gets ~720 tries a day;
	// all sources together get the 40 of the total plus each source's free first try: at most 512 remote sources (the
	// enrollTracked table) and 4 loopback ones (enrollSourceOf), so ~(40+512+4) = 556 per window, ~80k a day per serve:
	// with 8 live codes in 2^40, about 6e-7 a day. Raising any of these numbers weakens every invite; TestEnrollGateNumbers
	// holds them. Loopback never waits for a place in the table, so remote peers that fill it cannot keep out invitees who
	// come in through an ssh tunnel; and the account serve runs as has loopback sources of its own, so another local
	// account's refused codes cannot keep this account's own laptop (whose tunnel arrives as this account) out either.
	enrollIPFailures    = 5
	enrollTotalFailures = 40
	enrollWindow        = 10 * time.Minute
	enrollTracked       = 512
)

// enrollGate counts redemption attempts per source in a sliding window, and how many are running.
type enrollGate struct {
	byIP  map[enrollKey][]time.Time
	total []time.Time
	busy  int
}

// enrollSource is the address the gate counts an attempt from: sourceKey, except that every loopback address is one of two
// addresses, 127.0.0.1 and ::1 (the rest of 127/8 would otherwise be ~16M first tries for anyone on the box).
func enrollSource(remote string) netip.Addr {
	if ap, err := netip.ParseAddrPort(remote); err == nil && ap.Addr().Unmap().IsLoopback() {
		if ap.Addr().Unmap().Is4() {
			return netip.AddrFrom4([4]byte{127, 0, 0, 1})
		}
		return netip.IPv6Loopback()
	}
	return sourceKey(remote)
}

// enrollKey is one source the enroll gate counts: an address (enrollSource), and on loopback whether the peer runs as the
// account serve runs as.
type enrollKey struct {
	addr netip.Addr
	own  bool
}

// enrollSourceOf is the source of r: a loopback peer that Config.LoopbackOwn names as this account's own is a source apart
// from every other local account, so no other account on the box can use up its tries.
func (s *Server) enrollSourceOf(r *http.Request) enrollKey {
	key := enrollKey{addr: enrollSource(r.RemoteAddr)}
	if key.addr.IsLoopback() && s.cfg.LoopbackOwn != nil {
		if c, ok := r.Context().Value(connKey{}).(net.Conn); ok {
			key.own = s.cfg.LoopbackOwn(c)
		}
	}
	return key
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
func (s *Server) enrollBlocked(ip enrollKey, now time.Time) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.enroll.blockedLocked(ip, now)
}

func (g *enrollGate) blockedLocked(ip enrollKey, now time.Time) bool {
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
// requests cannot all pass the check before any is counted (REVIEW-1684b B2). A remote source the table cannot track is
// refused; loopback always has a place (enrollSourceOf bounds it to four).
// enrollRefund gives an attempt back when it was not the caller's failure (a code that redeemed, or the box's own fault).
func (s *Server) enrollReserve(ip enrollKey, now time.Time) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	g := &s.enroll
	if g.blockedLocked(ip, now) {
		return false
	}
	if g.byIP == nil {
		g.byIP = make(map[enrollKey][]time.Time)
	}
	if _, known := g.byIP[ip]; !known && !ip.addr.IsLoopback() && len(g.byIP) >= enrollTracked {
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

func (s *Server) enrollRefund(ip enrollKey) {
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
	ip, now := s.enrollSourceOf(r), s.now()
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

// guardClient is the guard of the routes a laptop gets its client from: a token (guardAny), or an invite code that is
// still unused. Showing a code here does not spend it.
func (s *Server) guardClient(next handler) http.Handler {
	byToken := s.guardAny(next)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		code, invite := strings.CutPrefix(r.Header.Get("Authorization"), inviteScheme)
		if !invite || s.cfg.Enroller == nil {
			byToken.ServeHTTP(w, r)
			return
		}
		if r.ProtoMajor != 2 {
			s.noteRefusal(r, "", KindProtocol)
			refuse(w, KindProtocol, "HTTP/2 is required")
			return
		}
		if !s.acquireTotal() {
			s.noteRefusal(r, "", KindLimit)
			refuse(w, KindLimit, "serve is at its request limit")
			return
		}
		defer s.releaseTotal()
		if _, kind, message := s.checkInvite(r, code); kind != "" {
			s.noteRefusal(r, "", kind)
			refuse(w, kind, message)
			return
		}
		if !s.acquireToken(inviteGrant) {
			s.noteRefusal(r, inviteGrant, KindLimit)
			refuse(w, KindLimit, "too many concurrent requests for this invite")
			return
		}
		defer s.releaseToken(inviteGrant)
		if !s.acquireMember() {
			s.noteRefusal(r, inviteGrant, KindLimit)
			refuse(w, KindLimit, "too many concurrent requests for this account")
			return
		}
		defer s.releaseMember()
		s.markAuthed(r.Context()) // a download over a slow link outlasts the time an unauthenticated connection may stay
		next(w, r, Grant{Name: inviteGrant})
	})
}

// checkInvite asks whether code (in its canonical spelling) is a live invite, under the limits /v2/enroll puts on codes: a
// refused one counts against its source, so these routes are no cheaper a place to try codes. A "" kind admits.
func (s *Server) checkInvite(r *http.Request, code string) (InviteAnchors, Kind, string) {
	var anchors InviteAnchors
	if !s.enrollSlot() {
		return anchors, KindLimit, "enrollment is busy; try again in a moment"
	}
	defer s.enrollSlotDone()
	ip := s.enrollSourceOf(r)
	if !s.enrollReserve(ip, s.now()) {
		return anchors, KindLimit, "too many refused invites; try again later"
	}
	err := ErrEnrollCode
	if invitecode.Valid(code) {
		ctx, cancel := context.WithTimeout(r.Context(), enrollTimeout)
		defer cancel()
		anchors, err = s.cfg.Enroller.Check(ctx, code)
	}
	switch {
	case errors.Is(err, ErrEnrollCode):
		return anchors, KindAuth, "this invite is not valid (it may be used, expired or for another account)"
	case err != nil:
		s.enrollRefund(ip) // the box's failure, not the caller's
		s.cfg.Log.ErrorContext(r.Context(), "invite check failed", "err", err)
		return anchors, KindUnavailable, "the box could not check the invite; try again"
	}
	s.enrollRefund(ip)
	return anchors, "", ""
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

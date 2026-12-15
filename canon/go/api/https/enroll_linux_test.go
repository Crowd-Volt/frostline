package https

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type fakeEnroller struct {
	err    error
	calls  int
	checks int
}

func (f *fakeEnroller) Check(_ context.Context, code string) (InviteAnchors, error) {
	f.checks++
	if f.err != nil {
		return InviteAnchors{}, f.err
	}
	if code != "K7Q29XPM" {
		return InviteAnchors{}, ErrEnrollCode
	}
	return InviteAnchors{Core: kitFingerprint(), PinSet: strings.Repeat("12", 32), Seq: 3}, nil
}

func (f *fakeEnroller) Enroll(_ context.Context, code string) (Enrollment, error) {
	f.calls++
	if f.err != nil || code != "K7Q29XPM" {
		if f.err != nil {
			return Enrollment{}, f.err
		}
		return Enrollment{}, ErrEnrollCode
	}
	return Enrollment{Token: "flt_x", Name: "laptop-1", Scopes: []string{"drive"}, Expires: 9}, nil
}

func postEnroll(t *testing.T, h *harness, body string) (int, string) {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodPost, h.server.URL+"/v2/enroll", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

// Without an Enroller the route does not exist.
func TestEnrollRouteAbsentWithoutEnroller(t *testing.T) {
	h := newHarness(t, &harnessOpts{})
	if code, _ := postEnroll(t, h, `{"code":"x"}`); code != http.StatusNotFound {
		t.Fatalf("status %d", code)
	}
}

// A refused code is one answer with no token, five of them close the door for the source until the window passes, and the
// Enroller is not asked while it is closed. Malformed bodies count as failures too.
func TestEnrollFailuresLockTheSourceOut(t *testing.T) {
	e := &fakeEnroller{}
	h := newHarness(t, &harnessOpts{enroller: e})
	now := time.Now()
	h.srv.now = func() time.Time { return now }
	if code, body := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != 200 || !strings.Contains(body, `"token":"flt_x"`) {
		t.Fatalf("a good code: %d %s", code, body)
	}
	for i := range 4 {
		if code, body := postEnroll(t, h, `{"code":"NNNNNNNN"}`); code != http.StatusUnauthorized || strings.Contains(body, "flt_") {
			t.Fatalf("refusal %d: %d %s", i, code, body)
		}
	}
	if code, _ := postEnroll(t, h, `{"code":"x","extra":1}`); code != http.StatusBadRequest {
		t.Fatalf("an unknown member: %d", code)
	}
	asked := e.calls
	if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusTooManyRequests || e.calls != asked {
		t.Fatalf("locked out: %d, enroller asked %d times", code, e.calls-asked)
	}
	now = now.Add(enrollWindow + time.Second)
	if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != 200 {
		t.Fatalf("after the window: %d", code)
	}
}

// A box failure is 503 and does not count against the caller.
func TestEnrollBoxFailureIsNotTheCallersFault(t *testing.T) {
	e := &fakeEnroller{err: io.ErrUnexpectedEOF}
	h := newHarness(t, &harnessOpts{enroller: e})
	for range 8 {
		if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusServiceUnavailable {
			t.Fatalf("status %d", code)
		}
	}
}

// Another address (or a /64) has its own count; the whole box has a total.
func TestEnrollSourceKey(t *testing.T) {
	if a, b := sourceKey("[2001:db8:1:2::1]:5"), sourceKey("[2001:db8:1:2:ffff::9]:6"); a != b {
		t.Fatalf("one /64 got two keys: %v %v", a, b)
	}
	if sourceKey("10.0.0.1:1") == sourceKey("10.0.0.2:1") || sourceKey("[::ffff:10.0.0.1]:1") != sourceKey("10.0.0.1:2") {
		t.Fatal("v4 keys")
	}
}

// Remote peers that fill the source table keep out other remote newcomers, but not a laptop that comes in on loopback (an
// ssh tunnel): its first try still reaches the Enroller.
func TestEnrollTableFullOfRemoteSourcesStillAdmitsLoopback(t *testing.T) {
	e := &fakeEnroller{}
	h := newHarness(t, &harnessOpts{enroller: e})
	now := time.Now()
	h.srv.now = func() time.Time { return now }
	for i := range enrollTracked {
		if !h.srv.enrollReserve(enrollKey{addr: netip.AddrFrom4([4]byte{100, 64, byte(i >> 8), byte(i)})}, now) {
			t.Fatalf("remote source %d was refused before the table was full", i)
		}
	}
	if h.srv.enrollReserve(enrollKey{addr: netip.MustParseAddr("100.65.0.1")}, now) {
		t.Fatal("a full table took another remote source")
	}
	if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusOK || e.calls != 1 {
		t.Fatalf("a loopback invitee behind a full table: %d, enroller asked %d times", code, e.calls)
	}
}

// Loopback has a place in the table whatever fills it, so it must stay a bounded set: one source per family.
func TestEnrollLoopbackIsOneSourcePerFamily(t *testing.T) {
	if enrollSource("127.0.0.7:1") != enrollSource("127.0.0.1:2") || enrollSource("[::1]:1") != netip.IPv6Loopback() ||
		enrollSource("10.0.0.1:1") != sourceKey("10.0.0.1:1") {
		t.Fatal("loopback is not one source per family")
	}
}

// Another local account's refused codes count against the shared loopback source, never against the loopback source of the
// account serve runs as: that account's own laptop, through an ssh tunnel, still redeems its invite after them. Each of the
// two sources still has its own budget, so guessing stays bounded on both.
func TestEnrollOtherLocalAccountCannotLockOutThisAccountsLoopback(t *testing.T) {
	e := &fakeEnroller{}
	h := newHarness(t, &harnessOpts{enroller: e})
	now := time.Now()
	h.srv.now = func() time.Time { return now }
	var own atomic.Bool
	h.srv.cfg.LoopbackOwn = func(net.Conn) bool { return own.Load() }
	for i := range enrollIPFailures {
		if code, _ := postEnroll(t, h, `{"code":"NNNNNNNN"}`); code != http.StatusUnauthorized {
			t.Fatalf("another account's refusal %d: %d", i, code)
		}
	}
	if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusTooManyRequests {
		t.Fatalf("the other account's source after its budget: %d, want 429", code)
	}
	own.Store(true)
	if code, body := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusOK || !strings.Contains(body, `"token":"flt_x"`) {
		t.Fatalf("this account's laptop after another account's refusals: %d %s", code, body)
	}
	for i := range enrollIPFailures {
		if code, _ := postEnroll(t, h, `{"code":"NNNNNNNN"}`); code != http.StatusUnauthorized {
			t.Fatalf("this account's refusal %d: %d", i, code)
		}
	}
	asked := e.calls
	if code, _ := postEnroll(t, h, `{"code":"K7Q29XPM"}`); code != http.StatusTooManyRequests || e.calls != asked {
		t.Fatalf("this account's own source after its budget: %d, enroller asked %d times", code, e.calls-asked)
	}
}

package https

import (
	"context"
	"crypto/sha256"
	"net/http"
	"strings"
	"testing"
	"time"
)

func (a *auditLog) snapshot() []Event {
	a.mu.Lock()
	defer a.mu.Unlock()
	return append([]Event(nil), a.events...)
}

func (a *auditLog) waitFor(t *testing.T, n int) []Event {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(5 * time.Millisecond) {
		if got := a.snapshot(); len(got) >= n {
			return got
		}
	}
	t.Fatalf("want %d audit events, have %+v", n, a.snapshot())
	return nil
}

// A refusal made before any route runs leaves one audit line, and a flood of the same refusal is folded into that line plus
// one summary, so it cannot rotate the real lines out of the bounded log (REVIEW-1671 nit 7).
func TestGuardRefusalsAreAudited(t *testing.T) {
	log := &auditLog{}
	h := newHarness(t, &harnessOpts{audit: log, token: "guessed", limits: Limits{RefusalWindow: 150 * time.Millisecond}})
	h.client.retry = nil
	for range 20 {
		if err := h.client.Check(context.Background()); err == nil {
			t.Fatal("a guessed token was accepted")
		}
	}
	first := log.waitFor(t, 1)
	if len(first) != 1 || first[0].Token != "-" || first[0].Route != "blob_head" || first[0].Outcome != "refused:auth" || first[0].Repeats != 0 {
		t.Fatalf("first line: %+v", first)
	}
	all := log.waitFor(t, 2)
	if len(all) != 2 || all[1].Repeats != 19 || all[1].Outcome != "refused:auth" || all[1].Token != "-" {
		t.Fatalf("summary line: %+v", all)
	}
	// A window that closed starts a new line.
	_ = h.client.Check(context.Background())
	if got := log.waitFor(t, 3); got[2].Repeats != 0 || got[2].Outcome != "refused:auth" {
		t.Fatalf("after the window: %+v", got)
	}
}

// Each kind of refusal, and each token, is its own key, and an authenticated one names the token and never the secret.
func TestGuardRefusalKindsAndTokensAreSeparateLines(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("kit build")))
	log := &auditLog{}
	h := newHarness(t, &harnessOpts{audit: log, grant: Grant{Name: "laptop"}, builds: map[Target]Digest{"darwin-arm64": want},
		build:  Build{Target: "darwin-arm64", Digest: sha256.Sum256([]byte("old"))},
		limits: Limits{RefusalWindow: time.Minute}})
	h.client.retry = nil
	_ = h.client.Check(context.Background()) // authenticated, stale
	stale, err := NewClient(h.server.URL, h.pin, "bad-secret-value", h.client.build, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	stale.retry = nil
	_ = stale.Check(context.Background()) // stale and unauthenticated
	got := log.waitFor(t, 2)
	if got[0].Token != "laptop" || got[0].Outcome != "refused:client_update" || got[1].Token != "-" || got[1].Outcome != "refused:client_update" {
		t.Fatalf("lines: %+v", got)
	}
	for _, ev := range got {
		if strings.Contains(string(ev.Token), "secret") {
			t.Fatalf("the secret reached the audit: %+v", ev)
		}
	}
}

// An HTTP/1 request is a refusal too, before the token is read.
func TestGuardAuditsAProtocolRefusal(t *testing.T) {
	log := &auditLog{}
	h := newHarness(t, &harnessOpts{audit: log, limits: Limits{RefusalWindow: time.Minute}})
	tlsConfig := ClientTLS(h.pin)
	tlsConfig.NextProtos = nil
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	hc := &http.Client{Transport: &http.Transport{TLSClientConfig: tlsConfig, Protocols: protocols}}
	defer hc.CloseIdleConnections()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := hc.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	got := log.waitFor(t, 1)
	if got[0].Outcome != "refused:protocol" || got[0].Route != "blob_put" || got[0].Token != "-" {
		t.Fatalf("line: %+v", got)
	}
}

//go:build linux

package https

import (
	"crypto/sha256"
	"net/http"
	"sync"
	"testing"
	"time"
)

// installHarness is a harness whose kit serves a small installer script, with the given audit window.
func installHarness(t *testing.T, audit *auditLog, window time.Duration) *harness {
	t.Helper()
	amd := []byte("amd64 front binary")
	builds := map[Target]Digest{"linux-amd64": Digest(sha256.Sum256(amd))}
	kit := &memKit{bins: map[Target][]byte{"linux-amd64": amd}, pins: builds, script: []byte("#!/bin/sh\necho install\n")}
	return newHarness(t, &harnessOpts{kit: kit, builds: builds, build: Build{Target: "linux-amd64"}, audit: audit, limits: Limits{RefusalWindow: window}})
}

func fetchInstall(t *testing.T, h *harness, n int) {
	t.Helper()
	var wg sync.WaitGroup
	sem := make(chan struct{}, 16)
	for range n {
		wg.Go(func() {
			sem <- struct{}{}
			defer func() { <-sem }()
			req, _ := http.NewRequestWithContext(t.Context(), http.MethodGet, h.server.URL+"/v1/install", nil)
			if resp, err := h.client.http.Do(req); err == nil {
				_ = resp.Body.Close()
			}
		})
	}
	wg.Wait()
}

// REVIEW-1712 S3 (probe RV1712 P1): an unauthenticated tailnet peer fetching /v1/install used to write one audit line per
// request, so it could rotate the member's real audit history away (audit.jsonl rotates at 16 MiB and keeps one .1). The
// fetches of one source now merge like refusals do: one line while the window is open.
func TestInstallRouteFetchesMergePerSource(t *testing.T) {
	audit := &auditLog{}
	h := installHarness(t, audit, time.Minute) // longer than the flood, however slow the machine is
	const n = 2000
	fetchInstall(t, h, n)
	lines := 0
	for _, ev := range audit.snapshot() {
		if ev.Route == "install" {
			lines++
			if ev.Token != "-" || ev.Outcome == "" {
				t.Fatalf("install line %+v", ev)
			}
		}
	}
	if lines != 1 {
		t.Fatalf("%d unauthenticated /v1/install fetches wrote %d audit lines (want one per source)", n, lines)
	}
}

// When the window closes, one more line says how many fetches followed the first.
func TestInstallRouteWindowEndWritesTheCount(t *testing.T) {
	audit := &auditLog{}
	h := installHarness(t, audit, 1500*time.Millisecond)
	fetchInstall(t, h, 5)
	got := audit.waitFor(t, 2)
	if len(got) != 2 || got[0].Route != "install" || got[0].Repeats != 0 || got[1].Route != "install" || got[1].Repeats != 4 || got[0].Outcome != got[1].Outcome {
		t.Fatalf("lines: %+v", got)
	}
}

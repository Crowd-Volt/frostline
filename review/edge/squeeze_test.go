package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// staticServer is a stand-in canvas server for static files: CanvasKit, a page asset, and a token's JSON.
func staticServer(t *testing.T) string {
	t.Helper()
	wasm := bytes.Repeat([]byte("canvaskit-wasm-bytes "), 4000)
	mux := http.NewServeMux()
	mux.HandleFunc("/canvaskit/canvaskit.wasm", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/wasm")
		w.Header().Set("Cache-Control", "public, max-age=86400")
		w.Header().Set("Vary", "Origin")
		w.Header().Set("Content-Length", strconv.Itoa(len(wasm))) // as live.py does: never chunked
		_, _ = w.Write(wasm)
	})
	mux.HandleFunc("/assets/index.js", func(w http.ResponseWriter, _ *http.Request) {
		js := strings.Repeat("export const page = 1;\n", 200)
		w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
		w.Header().Set("Content-Length", strconv.Itoa(len(js)))
		_, _ = io.WriteString(w, js)
	})
	mux.HandleFunc("/v1/devices", func(w http.ResponseWriter, _ *http.Request) {
		js := strings.Repeat(`{"devices":[]}`, 200)
		w.Header().Set("Content-Type", "text/javascript") // as if a token's reply were script: still never squeezed
		w.Header().Set("Content-Length", strconv.Itoa(len(js)))
		_, _ = io.WriteString(w, js)
	})
	up, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	behind := &http.Server{Handler: mux, ReadHeaderTimeout: time.Second}
	go func() { _ = behind.Serve(up) }()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	s := &server{lanes: 2, conns: map[net.Conn]*held{}, hosts: allowedHosts(l.Addr().String(), nil), upstreamHost: up.Addr().String(), upstream: func(ctx context.Context) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, "tcp", up.Addr().String())
	}}
	ctx, stop := context.WithCancel(t.Context())
	go s.serve(ctx, l)
	t.Cleanup(func() { stop(); _ = l.Close(); _ = behind.Close() })
	return l.Addr().String()
}

// get answers the reply's fields and its body, read whole and closed.
func get(t *testing.T, c *http.Client, url, accept string) (http.Header, []byte) {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, url, nil)
	if err != nil {
		t.Fatal(err)
	}
	if accept != "" {
		req.Header.Set("Accept-Encoding", accept)
	}
	r, err := c.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = r.Body.Close() }()
	body, err := io.ReadAll(r.Body)
	if err != nil {
		t.Fatal(err)
	}
	return r.Header, body
}

func gunzip(t *testing.T, b []byte) []byte {
	t.Helper()
	z, err := gzip.NewReader(bytes.NewReader(b))
	if err != nil {
		t.Fatal(err)
	}
	out, err := io.ReadAll(z)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestCanvasKitCrossesTheLinkGzippedAndWhole(t *testing.T) {
	at := staticServer(t)
	c := &http.Client{Transport: &http.Transport{DisableCompression: true}}
	plain, want := get(t, c, "http://"+at+"/canvaskit/canvaskit.wasm", "")
	if plain.Get("Content-Encoding") != "" {
		t.Fatal("a browser that does not take gzip was sent it")
	}
	for range 2 { // the second from what the edge kept, on the same connection
		r, body := get(t, c, "http://"+at+"/canvaskit/canvaskit.wasm", "gzip, deflate, br")
		if r.Get("Content-Encoding") != "gzip" || len(body) >= len(want)/4 {
			t.Fatalf("encoding %q, %d bytes of %d", r.Get("Content-Encoding"), len(body), len(want))
		}
		if !bytes.Equal(gunzip(t, body), want) {
			t.Fatal("the gzipped wasm is not the server's")
		}
		if r.Get("Content-Type") != "application/wasm" || r.Get("Cache-Control") != "public, max-age=86400" {
			t.Fatalf("the server's fields were lost: %v", r)
		}
		if v := r.Values("Vary"); len(v) != 1 || v[0] != "Origin, Accept-Encoding" {
			t.Fatalf("vary %q", v)
		}
	}
	r, body := get(t, c, "http://"+at+"/assets/index.js", "gzip")
	if r.Get("Content-Encoding") != "gzip" || !strings.HasPrefix(string(gunzip(t, body)), "export const page") {
		t.Fatal("the page's script was not squeezed")
	}
}

func TestOnlyStaticFilesAreSqueezed(t *testing.T) {
	at := staticServer(t)
	c := &http.Client{Transport: &http.Transport{DisableCompression: true}}
	if r, _ := get(t, c, "http://"+at+"/v1/devices", "gzip"); r.Get("Content-Encoding") != "" {
		t.Fatal("a reply outside the static files was squeezed")
	}
	if r, _ := get(t, c, "http://"+at+"/canvaskit/canvaskit.wasm", "gzip;q=0, identity"); r.Get("Content-Encoding") != "" {
		t.Fatal("gzip;q=0 was sent gzip")
	}
	if r, _ := get(t, c, "http://"+at+"/canvaskit/canvaskit.wasm?x=1", "gzip"); r.Get("Content-Encoding") != "" {
		t.Fatal("a static path with a query was squeezed")
	}
}

func TestASqueezedBodyIsKeptOnce(t *testing.T) {
	var z squeezer
	for i := range squeezeKept + 2 {
		if _, err := z.squeeze(bytes.Repeat([]byte{byte(i)}, 2048)); err != nil {
			t.Fatal(err)
		}
	}
	if len(z.kept) != squeezeKept || len(z.keys) != squeezeKept {
		t.Fatalf("kept %d, keys %d", len(z.kept), len(z.keys))
	}
	a, errA := z.squeeze(bytes.Repeat([]byte{9}, 2048))
	b, errB := z.squeeze(bytes.Repeat([]byte{9}, 2048))
	if errA != nil || errB != nil || len(a) == 0 || len(b) == 0 {
		t.Fatalf("squeeze: %v, %v, %d and %d bytes", errA, errB, len(a), len(b))
	}
	if &a[0] != &b[0] {
		t.Fatal("the same body was compressed twice")
	}
}

// Pages asking for the same file at once share one gzip, not one each.
func TestPagesAskingAtOnceShareOneSqueeze(t *testing.T) {
	var z squeezer
	body := make([]byte, 4<<20)
	for i := range body {
		body[i] = byte(i * 7 % 251)
	}
	const n = 16
	got := make([][]byte, n)
	start := make(chan struct{})
	var wg sync.WaitGroup
	for i := range n {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			gz, err := z.squeeze(body)
			if err != nil {
				t.Error(err)
				return
			}
			got[i] = gz
		}()
	}
	close(start)
	wg.Wait()
	for i := 1; i < n; i++ {
		if len(got[i]) == 0 || &got[i][0] != &got[0][0] {
			t.Fatalf("page %d got its own gzip", i)
		}
	}
	if len(z.working) != 0 {
		t.Fatalf("%d squeezes left under way", len(z.working))
	}
}

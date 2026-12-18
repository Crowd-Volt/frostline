package main

// The page's static files cross the browser's link gzipped: CanvasKit's wasm is 7.3 MB as live.py sends it and 2.9 MB
// gzipped, and on a lossy link one connection carries some 160 KB a second (a 50 ms link losing 2 %: 45 s against 18 s).
// Only static files the server serves to anyone are squeezed, never a reply that answers a token: a compressed secret
// beside text a page can choose leaks through its length (BREACH).

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"errors"
	"strconv"
	"strings"
	"sync"
)

const (
	squeezeMost  = 16 << 20 // a body past this passes as it is
	squeezeLeast = 1 << 10  // and one under this: its gzip head costs what it saves
	squeezeKept  = 8        // bodies whose gzip is kept
)

// squeezePaths are the static files: the page's built assets and CanvasKit.
var squeezePaths = []string{"/assets/", "/canvaskit/"}

var squeezeTypes = []string{"application/wasm", "text/javascript", "application/javascript", "text/css"}

// squeezable: a GET for a static file, from a browser that takes gzip, answered 200 with a length and a type worth it.
func squeezable(request, reply *head, size int64) bool {
	method, rest, _ := strings.Cut(request.first, " ")
	target, _, _ := strings.Cut(rest, " ")
	if method != "GET" || !strings.Contains(reply.first, " 200 ") || size < squeezeLeast || size > squeezeMost {
		return false
	}
	if reply.fields.Get("Content-Encoding") != "" || reply.fields.Get("Content-Range") != "" {
		return false
	}
	if !takesGzip(request.fields.Get("Accept-Encoding")) {
		return false
	}
	static := false
	for _, p := range squeezePaths {
		static = static || (strings.HasPrefix(target, p) && !strings.ContainsAny(target, "?#"))
	}
	ctype, _, _ := strings.Cut(reply.fields.Get("Content-Type"), ";")
	known := false
	for _, t := range squeezeTypes {
		known = known || strings.EqualFold(strings.TrimSpace(ctype), t)
	}
	return static && known
}

// takesGzip: the Accept-Encoding names gzip, and not with q=0.
func takesGzip(accept string) bool {
	for _, part := range strings.Split(accept, ",") {
		name, params, _ := strings.Cut(strings.TrimSpace(part), ";")
		if !strings.EqualFold(strings.TrimSpace(name), "gzip") {
			continue
		}
		q := strings.ReplaceAll(strings.TrimSpace(params), " ", "")
		return q != "q=0" && q != "q=0.0" && q != "q=0.00" && q != "q=0.000"
	}
	return false
}

// squeezer keeps the last few bodies' gzip, by the body's sha256: the same file is compressed once, even when many
// pages ask for it at the same moment (a burst of reloads must not cost one best-level gzip of the wasm each).
type squeezer struct {
	mu      sync.Mutex
	kept    map[[32]byte][]byte
	keys    [][32]byte
	working map[[32]byte]*squeezing
}

var errSqueezeStopped = errors.New("edge: a gzip stopped before it ended")

// squeezing is one gzip under way: those asking for the same body wait for it.
type squeezing struct {
	done chan struct{}
	gz   []byte
	err  error
}

func (z *squeezer) squeeze(body []byte) ([]byte, error) {
	key := sha256.Sum256(body)
	z.mu.Lock()
	if gz, ok := z.kept[key]; ok {
		z.mu.Unlock()
		return gz, nil
	}
	if w, ok := z.working[key]; ok {
		z.mu.Unlock()
		<-w.done
		return w.gz, w.err
	}
	if z.working == nil {
		z.working = make(map[[32]byte]*squeezing)
	}
	w := &squeezing{done: make(chan struct{}), err: errSqueezeStopped}
	z.working[key] = w
	z.mu.Unlock()
	defer func() { // even when gzip panics: no one waits on this key for ever
		z.mu.Lock()
		delete(z.working, key)
		if w.err == nil {
			z.keep(key, w.gz)
		}
		z.mu.Unlock()
		close(w.done)
	}()
	w.gz, w.err = gzipped(body)
	return w.gz, w.err
}

// keep holds gz for key, dropping the oldest past squeezeKept. z.mu is held.
func (z *squeezer) keep(key [32]byte, gz []byte) {
	if z.kept == nil {
		z.kept = make(map[[32]byte][]byte)
	}
	if _, ok := z.kept[key]; ok {
		return
	}
	if len(z.keys) >= squeezeKept {
		delete(z.kept, z.keys[0])
		z.keys = z.keys[1:]
	}
	z.kept[key] = gz
	z.keys = append(z.keys, key)
}

func gzipped(body []byte) ([]byte, error) {
	var out bytes.Buffer
	w, err := gzip.NewWriterLevel(&out, gzip.BestCompression)
	if err != nil {
		return nil, err
	}
	if _, err := w.Write(body); err != nil {
		return nil, err
	}
	if err := w.Close(); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

// squeezedHead is reply's head for a gzipped body of n bytes: its own fields, less its length, plus the encoding.
func squeezedHead(reply *head, n int) []byte {
	var b bytes.Buffer
	lines := strings.Split(strings.TrimRight(string(reply.raw), "\r\n"), "\n")
	for i, line := range lines {
		line = strings.TrimRight(line, "\r")
		if i > 0 {
			name, _, _ := strings.Cut(line, ":")
			switch strings.ToLower(strings.TrimSpace(name)) {
			case "content-length", "content-encoding", "etag", "accept-ranges":
				continue
			case "vary":
				continue // said below, with Accept-Encoding in it
			}
		}
		b.WriteString(line)
		b.WriteString("\r\n")
	}
	vary := "Accept-Encoding"
	for _, v := range reply.fields.Values("Vary") {
		vary = v + ", " + vary
	}
	b.WriteString("Vary: " + vary + "\r\n")
	b.WriteString("Content-Encoding: gzip\r\n")
	b.WriteString("Content-Length: " + strconv.Itoa(n) + "\r\n\r\n")
	return b.Bytes()
}

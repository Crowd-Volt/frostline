package rn

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// pxFront is a front on a fake Metro at addr, with its files in a fresh folder. The packager owner check is this
// account (TestProxyPeerSocketNamesThisAccount covers the kernel path).
func pxFront(t *testing.T, addr string, prewarm bool) (f *Front, dir string) {
	t.Helper()
	dir = t.TempDir()
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		t.Fatal(err)
	}
	p, _ := strconv.Atoi(port)
	cfg := FrontConfig{UpstreamHost: host, UpstreamPort: p, LogPath: filepath.Join(dir, "front.log"), EventsPath: filepath.Join(dir, "events.jsonl"),
		ReadyPath: filepath.Join(dir, "ready.json")}
	if prewarm {
		cfg.PrewarmPath = filepath.Join(dir, "prewarm.json")
	}
	f = NewFront(cfg)
	f.peerUID = func(net.Conn) (uint32, bool) { return uint32(os.Getuid()), true } // #nosec G115 -- a uid
	t.Cleanup(f.Close)
	return f, dir
}

// pxListen is a loopback TCP listener closed at the end of the test.
func pxListen(t *testing.T) net.Listener {
	t.Helper()
	var lc net.ListenConfig
	ln, err := lc.Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	return ln
}

// pxMap is v as an object, failing the test when it is not one.
func pxMap(t *testing.T, v any) map[string]any {
	t.Helper()
	m, ok := v.(map[string]any)
	if !ok {
		t.Fatalf("%v is not an object", v)
	}
	return m
}

// pxPair is a connected pair of Unix stream sockets (both ends can end their write side).
func pxPair(t *testing.T) (client, server net.Conn) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err != nil {
		t.Fatal(err)
	}
	conns := make([]net.Conn, 2)
	for i, fd := range fds {
		file := os.NewFile(uintptr(fd), "pair")
		c, err := net.FileConn(file)
		_ = file.Close()
		if err != nil {
			t.Fatal(err)
		}
		conns[i] = c
	}
	t.Cleanup(func() { _ = conns[0].Close() })
	return conns[0], conns[1]
}

// pxAsk sends one device request through Handle and returns everything the front answered.
func pxAsk(t *testing.T, f *Front, request string) []byte {
	t.Helper()
	client, server := pxPair(t)
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.Handle(server)
	}()
	if _, err := client.Write([]byte(request)); err != nil {
		t.Fatal(err)
	}
	closeWrite(client)
	answer, err := io.ReadAll(client)
	if err != nil {
		t.Fatal(err)
	}
	<-done
	return answer
}

func pxRead(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path) // #nosec G304 -- the test's own file
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func pxStat(f *Front, name string) int {
	f.logMu.Lock()
	defer f.logMu.Unlock()
	return f.stats[name]
}

// pxMetro is a fake Metro: an Expo manifest at "/", a streamed bundle, /status, and whatever extra handlers say.
type pxMetro struct {
	extra    map[string]http.HandlerFunc
	srv      *httptest.Server
	slug     atomic.Pointer[string]
	hold     chan struct{}
	requests atomic.Int64
	held     atomic.Bool
}

func newMetro(t *testing.T) *pxMetro {
	t.Helper()
	m := &pxMetro{extra: map[string]http.HandlerFunc{}, hold: make(chan struct{})}
	demo := "demo"
	m.slug.Store(&demo)
	m.srv = httptest.NewServer(http.HandlerFunc(m.serve))
	t.Cleanup(m.srv.Close)
	t.Cleanup(func() { close(m.hold) }) // runs first: a held request ends before the server closes
	return m
}

func pxFlush(w http.ResponseWriter) {
	if fl, ok := w.(http.Flusher); ok {
		fl.Flush()
	}
}

func (m *pxMetro) addr() string { return strings.TrimPrefix(m.srv.URL, "http://") }

func (m *pxMetro) manifest() string {
	return `{"id":"x","launchAsset":{"url":"http://` + m.addr() + `/index.bundle?platform=ios&dev=true&minify=false&other=1"},` +
		`"runtimeVersion":"1","extra":{"expoClient":{"slug":"` + *m.slug.Load() + `","name":"Demo"}}}`
}

func (m *pxMetro) serve(w http.ResponseWriter, r *http.Request) {
	if h := m.extra[r.URL.Path]; h != nil {
		h(w, r)
		return
	}
	switch r.URL.Path {
	case "/":
		if m.requests.Add(1) > 1 && m.held.Load() {
			<-m.hold
		}
		w.Header().Set("Content-Type", "application/expo+json")
		_, _ = io.WriteString(w, m.manifest())
	case "/index.bundle":
		w.Header().Set("Content-Type", "multipart/mixed; boundary=\"b\"")
		_, _ = io.WriteString(w, "--b\r\nContent-Type: application/json\r\n\r\n{\"done\":5,\"total\":10}\r\n")
		pxFlush(w)
		_, _ = io.WriteString(w, "--b\r\nX-Http-Status: 200\r\nContent-Type: application/javascript\r\n\r\nvar app = 1;\r\n--b--\r\n")
	case "/status":
		_, _ = io.WriteString(w, "packager-status:running")
	default:
		http.NotFound(w, r)
	}
}

func TestProxyDeviceCannotUseControlPathsIncludingWebSocketUpgrade(t *testing.T) {
	f, _ := pxFront(t, "127.0.0.1:9", false)
	for _, verb := range []string{"app", "ready", "upstream", "reload"} {
		t.Run(verb, func(t *testing.T) {
			answer := pxAsk(t, f, "GET /__frostline/"+verb+" HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
			if !bytes.HasPrefix(answer, []byte("HTTP/1.1 404")) {
				t.Fatalf("answer = %q", answer)
			}
		})
	}
	if n := pxStat(f, "reload_sent"); n != 0 {
		t.Fatalf("reload_sent = %d", n)
	}
}

func TestProxyNoMetroAnswers502AndLogsTheError(t *testing.T) {
	ln := pxListen(t)
	addr := ln.Addr().String()
	_ = ln.Close()
	f, dir := pxFront(t, addr, false)
	answer := pxAsk(t, f, "GET / HTTP/1.1\r\nHost: x\r\n\r\n")
	if !bytes.HasPrefix(answer, []byte("HTTP/1.1 502 Bad Gateway\r\n")) || !bytes.Contains(answer, []byte("nothing answers at "+addr+" (Connection refused)")) ||
		!bytes.Contains(answer, []byte("--port "+addr[strings.LastIndex(addr, ":")+1:]+")")) {
		t.Fatalf("answer = %q", answer)
	}
	log := pxRead(t, filepath.Join(dir, "front.log"))
	if !strings.Contains(log, " error GET / HTTP/1.1 [Errno "+strconv.Itoa(int(syscall.ECONNREFUSED))+"] Connection refused\n") || pxStat(f, "errors") != 1 {
		t.Fatalf("log = %s", log)
	}
	app := pxMap(t, f.Status()["app"])
	if m := pxMap(t, app["manifest"]); m["state"] != "failed" || app["upstream_answering"] != false {
		t.Fatalf("app = %v", app)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), `"level": "error", "kind": "metro", "message": "the app did not get the manifest from Metro at `) {
		t.Fatal("no event row")
	}
}

func TestProxyPackagerWithAnotherOwnerIsClosedBeforeUse(t *testing.T) {
	ln := pxListen(t)
	got := make(chan []byte, 1)
	go func() {
		c, aerr := ln.Accept()
		if aerr != nil {
			got <- nil
			return
		}
		data, _ := io.ReadAll(c)
		_ = c.Close()
		got <- data
	}()
	f, _ := pxFront(t, ln.Addr().String(), false)
	f.peerUID = func(net.Conn) (uint32, bool) { return uint32(os.Getuid() + 1), true }           // #nosec G115 -- a uid
	if _, err := f.upstreamConnect(context.Background(), time.Second); err != errPackagerOwner { //nolint:errorlint // the sentinel itself
		t.Fatalf("err = %v", err)
	}
	if data := <-got; len(data) != 0 {
		t.Fatalf("the packager got %q", data)
	}
	if pxMap(t, f.Status()["app"])["upstream_answering"] != false || pxStat(f, "upstream_refused") != 1 {
		t.Fatal("the refusal was not recorded")
	}
}

func TestProxyCheckUpstream(t *testing.T) {
	m := newMetro(t)
	f, _ := pxFront(t, m.addr(), false)
	up := f.CheckUpstream()
	if !up.Answering || up.Status != "HTTP/1.1 200 OK" || up.Packager == nil || !*up.Packager || up.Error != "" || up.Name != m.addr() {
		t.Fatalf("up = %+v", up)
	}
	m.srv.Close()
	if up = f.CheckUpstream(); up.Answering || !strings.HasPrefix(up.Error, "nothing answers at "+m.addr()+" (") {
		t.Fatalf("up = %+v", up)
	}
}

func TestProxyUpstreamBroadcastSendsAMaskedPackagerMessage(t *testing.T) {
	for _, message := range []string{reloadUpstream, devMenuUpstream} {
		upstreamBroadcastSends(t, message)
	}
}

func upstreamBroadcastSends(t *testing.T, message string) {
	t.Helper()
	nonce, mask := []byte("fixture-nonce-16"), []byte("test")
	key := base64.StdEncoding.EncodeToString(nonce)
	ln := pxListen(t)
	type seen struct{ request, frame []byte }
	got := make(chan seen, 1)
	go func() {
		c, aerr := ln.Accept()
		if aerr != nil {
			got <- seen{}
			return
		}
		defer func() { _ = c.Close() }()
		head, _, _, _ := readHead(c)
		_, _ = c.Write([]byte("HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: " + string(wsAccept([]byte(key))) + "\r\n\r\n"))
		frame, _ := io.ReadAll(c)
		got <- seen{head, frame}
	}()
	f, _ := pxFront(t, ln.Addr().String(), false)
	f.random = bytes.NewReader(append(append([]byte(nil), nonce...), mask...))
	if !f.upstreamBroadcast(message) {
		t.Fatal("upstreamBroadcast failed")
	}
	s := <-got
	if !bytes.HasPrefix(s.request, []byte("GET /message HTTP/1.1\r\n")) || !bytes.Contains(s.request, []byte("Sec-WebSocket-Key: "+key)) {
		t.Fatalf("request = %q", s.request)
	}
	if len(s.frame) < 6 || !bytes.Equal(s.frame[:6], append([]byte{0x81, 0x80 | byte(len(s.frame)-6)}, mask...)) {
		t.Fatalf("frame = %x", s.frame)
	}
	decoded := make([]byte, len(s.frame)-6)
	for i, b := range s.frame[6:] {
		decoded[i] = b ^ mask[i%4]
	}
	if string(decoded) != message {
		t.Fatalf("payload = %q", decoded)
	}
}

func TestProxyPrewarmTimeoutReturnsTypedFailure(t *testing.T) {
	ln := pxListen(t)
	accepted := make(chan net.Conn, 1)
	go func() {
		c, _ := ln.Accept()
		accepted <- c
	}()
	f, _ := pxFront(t, ln.Addr().String(), true)
	got := f.Prewarm(context.Background(), 50*time.Millisecond)
	if got["state"] != "timeout" || got["error"] != "Metro did not finish prewarming within 0.05 s" {
		t.Fatalf("prewarm = %v", got)
	}
	// The prewarm runs on behind the answer. The limit may pass before it has dialed, so wait for its request, and only
	// then end the front: a Metro that never answers is a read only Close ends.
	c := <-accepted
	if c == nil {
		t.Fatal("the listener ended before the prewarm dialed")
	}
	defer func() { _ = c.Close() }()
	if head, _, ok, err := readHead(c); !ok {
		t.Fatalf("request = %q, %v", head, err)
	}
	f.Close()
}

func TestProxyPrewarmHoldsTheManifestAndWarmsTheBundle(t *testing.T) {
	m := newMetro(t)
	f, dir := pxFront(t, m.addr(), true)
	got := f.Prewarm(context.Background(), 10*time.Second)
	if got["state"] != "done" || got["status"] != 200 || got["modules_done"] == nil {
		t.Fatalf("prewarm = %v", got)
	}
	receipt := pxRead(t, filepath.Join(dir, "prewarm.json"))
	if !strings.HasPrefix(receipt, `{"state": "done", "upstream": "`+m.addr()+`", "started": `) ||
		!strings.Contains(receipt, `"variant": {"dev": "true", "minify": "false"}`) || !strings.Contains(receipt, `"path": "/index.bundle?platform=ios&dev=true&minify=false&other=1"`) {
		t.Fatalf("receipt = %s", receipt)
	}
	ready := pxRead(t, filepath.Join(dir, "ready.json"))
	if !strings.HasPrefix(ready, `{"state": "ready", "detail": "the manifest is held (`) || !strings.Contains(ready, `"manifest_status": 200}`) {
		t.Fatalf("ready = %s", ready)
	}
	if front := pxMap(t, f.Status()["front"]); front["state"] != "ready" {
		t.Fatalf("status = %v", front)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "front.log")), " prewarm {\"state\": \"done\"") {
		t.Fatal("no prewarm log line")
	}

	// the device's own manifest request (its own user agent and client id) is answered from the hold
	request := "GET / HTTP/1.1\r\nHost: " + "127.0.0.1:" + strconv.Itoa(f.upstreamPort) + "\r\nExpo-Platform: ios\r\nAccept: application/expo+json,application/json\r\n" +
		"Accept-Encoding: gzip\r\nUser-Agent: fwdrn/1\r\nExpo-Dev-Client-Id: 1234\r\n\r\n"
	answer := pxAsk(t, f, request)
	if !bytes.HasPrefix(answer, []byte("HTTP/1.1 200 OK\r\n")) || !bytes.Contains(answer, []byte("Content-Length: "+strconv.Itoa(len(m.manifest()))+"\r\nConnection: close\r\n\r\n")) ||
		!bytes.HasSuffix(answer, []byte(m.manifest())) {
		t.Fatalf("answer = %q", answer)
	}
	head := pxAsk(t, f, strings.Replace(request, "GET", "HEAD", 1))
	if !bytes.HasSuffix(head, []byte("Connection: close\r\n\r\n")) {
		t.Fatalf("HEAD answer = %q", head)
	}
	f.wg.Wait() // the revalidation behind the answer
	log := pxRead(t, filepath.Join(dir, "front.log"))
	if !strings.Contains(log, "manifest revalidated / changed=0\n") {
		t.Fatalf("log = %s", log)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), "the app got the held manifest for "+m.addr()+" at once") {
		t.Fatal("no held-manifest event")
	}
	app := pxMap(t, f.Status()["app"])
	if man := pxMap(t, app["manifest"]); man["state"] != "loaded" || man["from_manifest_copy"] != true {
		t.Fatalf("app = %v", app)
	}

	// a different project on the same upstream drops everything held
	other := "other"
	m.slug.Store(&other)
	f.manMu.Lock()
	for k := range f.revalidating {
		f.revalidating[k] = 0
	}
	f.manMu.Unlock()
	pxAsk(t, f, request)
	f.wg.Wait()
	if f.readyState() != "waiting" || len(f.ManifestsPublic()) != 0 {
		t.Fatalf("ready = %s, held = %v", f.readyState(), f.ManifestsPublic())
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), `Metro now answers a different project or configuration`) {
		t.Fatal("no drop event")
	}
}

func TestProxyCredentialedManifestIsRelayedAndNeverHeld(t *testing.T) {
	m := newMetro(t)
	f, _ := pxFront(t, m.addr(), false)
	answer := pxAsk(t, f, "GET / HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer t\r\nConnection: keep-alive\r\n\r\n")
	if !bytes.HasSuffix(answer, []byte(m.manifest())) {
		t.Fatalf("answer = %q", answer)
	}
	f.wg.Wait()
	if len(f.ManifestsPublic()) != 0 {
		t.Fatal("a credentialed answer was held")
	}
	pxAsk(t, f, "GET / HTTP/1.1\r\nHost: x\r\nExpo-Platform: android\r\n\r\n")
	f.wg.Wait()
	if held := f.ManifestsPublic(); len(held) != 1 || held[0].Path != "/" {
		t.Fatalf("held = %v", held)
	}
}

func TestProxyManifestWaitFallbackAnswersFromTheHold(t *testing.T) {
	m := newMetro(t)
	f, dir := pxFront(t, m.addr(), false)
	if got := f.Prewarm(context.Background(), 10*time.Second); got["state"] != "done" {
		t.Fatalf("prewarm = %v", got)
	}
	m.held.Store(true) // Metro is now slow to start answering the manifest
	f.tun.manifestWait = 20 * time.Millisecond
	held := f.findManifest([]byte("/"), headers{{k: "expo-platform", v: "ios"}, {k: "accept", v: "application/expo+json,application/json"},
		{k: "host", v: "127.0.0.1:" + strconv.Itoa(f.upstreamPort)}})
	if held == nil {
		t.Fatal("nothing held")
	}
	client, server := pxPair(t)
	up, err := f.upstreamConnect(context.Background(), time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := up.Write([]byte("GET / HTTP/1.1\r\nHost: x\r\n\r\n")); err != nil {
		t.Fatal(err)
	}
	served := make(chan bool, 1)
	go func() {
		served <- f.manifestWaitFallback(server, up, []byte("GET / HTTP/1.1"), held.headers)
		_ = server.Close()
	}()
	answer, _ := io.ReadAll(client)
	if !<-served || !bytes.HasSuffix(answer, []byte(m.manifest())) {
		t.Fatalf("served = false or answer = %q", answer)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), "had not answered the app manifest after 0 s") {
		t.Fatal("no fallback event")
	}
}

func TestProxyStreamsAChunkedBundleByteForByte(t *testing.T) {
	m := newMetro(t)
	m.extra["/main.bundle"] = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/javascript")
		_, _ = io.WriteString(w, "var a = 1;\n")
		pxFlush(w)
		_, _ = io.WriteString(w, "var b = 2;\n")
	}
	f, dir := pxFront(t, m.addr(), false)
	answer := pxAsk(t, f, "GET /main.bundle?platform=ios HTTP/1.1\r\nHost: x\r\n\r\n")
	if !bytes.Contains(answer, []byte("Transfer-Encoding: chunked")) {
		t.Fatalf("answer was not relayed as it arrived: %q", answer)
	}
	resp, err := http.ReadResponse(bufio.NewReader(bytes.NewReader(answer)), nil)
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	_ = resp.Body.Close()
	if string(body) != "var a = 1;\nvar b = 2;\n" {
		t.Fatalf("body = %q", body)
	}
	bundle := pxMap(t, pxMap(t, f.Status()["app"])["bundle"])
	if bundle["state"] != "loaded" || bundle["bytes"] != len(answer) || pxStat(f, "streamed") != 1 {
		t.Fatalf("bundle = %v", bundle)
	}
	log := pxRead(t, filepath.Join(dir, "front.log"))
	if !strings.Contains(log, " http GET /main.bundle?platform=ios HTTP/1.1 up=") || !strings.Contains(log, " streamed\n") {
		t.Fatalf("log = %s", log)
	}
}

func TestProxyDechunksABufferedAnswer(t *testing.T) {
	m := newMetro(t)
	m.extra["/symbolicate"] = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain")
		_, _ = io.WriteString(w, "part one ")
		pxFlush(w)
		_, _ = io.WriteString(w, "part two")
	}
	f, _ := pxFront(t, m.addr(), false)
	answer := pxAsk(t, f, "POST /symbolicate HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}")
	if bytes.Contains(answer, []byte("chunked")) || !bytes.Contains(answer, []byte("Content-Length: 17\r\n\r\npart one part two")) {
		t.Fatalf("answer = %q", answer)
	}
}

func pxWSFrame(op byte, payload []byte) []byte {
	mask := []byte{1, 2, 3, 4}
	frame := append([]byte{0x80 | op, 0x80 | byte(len(payload))}, mask...)
	for i, b := range payload {
		frame = append(frame, b^mask[i%4])
	}
	return frame
}

func TestProxyOwnMessageSocketAnswersPingsReloadsAndOpensTheDevMenu(t *testing.T) {
	m := newMetro(t) // answers the upgrade with 404: the front's own socket takes it
	f, dir := pxFront(t, m.addr(), false)
	client, server := pxPair(t)
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.Handle(server)
	}()
	key := "dGhlIHNhbXBsZSBub25jZQ=="
	if _, err := client.Write([]byte("GET /message?role=ios HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: " + key + "\r\n\r\n")); err != nil {
		t.Fatal(err)
	}
	r := bufio.NewReader(client)
	head, _, ok, err := readHead(r)
	if err != nil || !ok || !bytes.Contains(head, []byte("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")) {
		t.Fatalf("head = %q, %v", head, err)
	}
	if _, err := client.Write(pxWSFrame(0x9, []byte("hi"))); err != nil {
		t.Fatal(err)
	}
	pong := make([]byte, 4)
	if _, err := io.ReadFull(r, pong); err != nil || !bytes.Equal(pong, []byte{0x8a, 2, 'h', 'i'}) {
		t.Fatalf("pong = %x, %v", pong, err)
	}
	if got := f.Reload(); got["ok"] != true || got["reload_sent"] != 1 || got["message_sockets"] != 1 {
		t.Fatalf("reload = %v", got)
	}
	frame := make([]byte, 2+len(reloadMessage))
	if _, err := io.ReadFull(r, frame); err != nil || !bytes.Equal(frame, wsTextFrame([]byte(reloadMessage))) {
		t.Fatalf("frame = %q, %v", frame, err)
	}
	if got := f.DevMenu(); got["ok"] != true || got["devmenu_sent"] != 1 || got["message_sockets"] != 1 {
		t.Fatalf("devmenu = %v", got)
	}
	frame = make([]byte, 2+len(devMenuMessage))
	if _, err := io.ReadFull(r, frame); err != nil || !bytes.Equal(frame, wsTextFrame([]byte(devMenuMessage))) {
		t.Fatalf("devmenu frame = %q, %v", frame, err)
	}
	if _, err := client.Write(pxWSFrame(0x8, nil)); err != nil {
		t.Fatal(err)
	}
	closing := make([]byte, 4)
	if _, err := io.ReadFull(r, closing); err != nil || !bytes.Equal(closing, []byte{0x88, 0x02, 0x03, 0xe8}) {
		t.Fatalf("close = %x, %v", closing, err)
	}
	<-done
	if log := pxRead(t, filepath.Join(dir, "front.log")); !strings.Contains(log, " ws close GET /message?role=ios HTTP/1.1 frames=2\n") {
		t.Fatalf("log = %s", log)
	}
	if pxStat(f, "ws_active") != 0 || pxStat(f, "ws_frames") != 2 || pxStat(f, "reload_sent") != 1 || pxStat(f, "devmenu_sent") != 1 {
		t.Fatal("stats were not kept")
	}
}

// unmask decodes one short masked client text frame.
func unmask(frame []byte) []byte {
	if len(frame) < 6 {
		return nil
	}
	out := make([]byte, len(frame)-6)
	for i, b := range frame[6:] {
		out[i] = b ^ frame[2+i%4]
	}
	return out
}

func TestProxyRelaysAWebSocketMetroTakesAndReloadsThroughMetro(t *testing.T) {
	relayThenReload(t, "200 OK")
}

// Expo's Metro answers POST /reload 404 (MEASURED 2026-12-19, Expo SDK 58): the reload then goes through Metro's message socket.
func TestProxyReloadFallsBackToMetrosMessageSocketWhenMetroHasNoReloadRoute(t *testing.T) {
	relayThenReload(t, "404 Not Found")
}

func relayThenReload(t *testing.T, reloadStatus string) {
	t.Helper()
	ln := pxListen(t)
	reloads := make(chan string, 2)
	go func() {
		for {
			c, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			go func(c net.Conn) {
				defer func() { _ = c.Close() }()
				head, rest, _, _ := readHead(c)
				if bytes.HasPrefix(head, []byte("POST /reload ")) {
					reloads <- string(head) // before the answer: after it the front opens its next connection, which could be noted first
					_, _ = c.Write([]byte("HTTP/1.1 " + reloadStatus + "\r\nContent-Length: 0\r\n\r\n"))
					return
				}
				if _, key, found := bytes.Cut(head, []byte("Sec-WebSocket-Key: ")); found { // the front's own broadcast
					key, _, _ = bytes.Cut(key, crlf)
					_, _ = c.Write([]byte("HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: " + string(wsAccept(key)) + "\r\n\r\n"))
					frame, _ := io.ReadAll(c)
					reloads <- "broadcast " + string(unmask(frame))
					return
				}
				_, _ = c.Write([]byte("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\nHELLO"))
				_, _ = c.Write(rest)
				_, _ = io.Copy(c, c) // echo
			}(c)
		}
	}()
	f, dir := pxFront(t, ln.Addr().String(), false)
	client, server := pxPair(t)
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.Handle(server)
	}()
	if _, err := client.Write([]byte("GET /message HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")); err != nil {
		t.Fatal(err)
	}
	r := bufio.NewReader(client)
	head, rest, ok, err := readHead(r)
	if err != nil || !ok || !bytes.HasPrefix(head, []byte("HTTP/1.1 101")) {
		t.Fatalf("head = %q, %v", head, err)
	}
	greeting := make([]byte, 5)
	n := copy(greeting, rest)
	if _, err = io.ReadFull(r, greeting[n:]); err != nil || string(greeting) != "HELLO" {
		t.Fatalf("greeting = %q, %v", greeting, err)
	}
	if _, err := client.Write([]byte("ping")); err != nil {
		t.Fatal(err)
	}
	echo := make([]byte, 4)
	if _, err := io.ReadFull(r, echo); err != nil || string(echo) != "ping" {
		t.Fatalf("echo = %q, %v", echo, err)
	}
	if got := f.Reload(); got["ok"] != true || got["reload_sent"] != 1 || got["message_sockets"] != 1 {
		t.Fatalf("reload = %v", got)
	}
	if h := <-reloads; !strings.HasPrefix(h, "POST /reload HTTP/1.1\r\nHost: "+f.UpstreamName()+"\r\nContent-Length: 0\r\nConnection: close") {
		t.Fatalf("reload request = %q", h)
	}
	if !strings.HasPrefix(reloadStatus, "200") {
		if h := <-reloads; h != "broadcast "+reloadUpstream {
			t.Fatalf("fallback = %q", h)
		}
	}
	select { // SEC-3510 F4: long enough for the fake Metro to read and report a second reload
	case h := <-reloads:
		t.Fatalf("one reload too many: %q", h)
	case <-time.After(500 * time.Millisecond):
	}
	closeWrite(client)
	_, _ = io.ReadAll(r)
	<-done
	if log := pxRead(t, filepath.Join(dir, "front.log")); !strings.Contains(log, " ws relayed GET /message HTTP/1.1 up=4 down=") {
		t.Fatalf("log = %s", log)
	}
	f.logMu.Lock()
	relayed := f.relayedMessage
	f.logMu.Unlock()
	if relayed != 0 || pxStat(f, "ws_relayed") != 1 {
		t.Fatalf("relayed = %d", relayed)
	}
}

func TestProxyHealthLoopDropsTheHoldWhenMetroStopsAnswering(t *testing.T) {
	m := newMetro(t)
	f, dir := pxFront(t, m.addr(), false)
	if got := f.Prewarm(context.Background(), 10*time.Second); got["state"] != "done" || f.readyState() != "ready" {
		t.Fatalf("prewarm = %v", got)
	}
	// Metro is replaced by something that accepts and says nothing: every check fails; the third check proves the loop
	// already finished the confirmed drop of the second.
	m.srv.Close()
	var lc net.ListenConfig
	ln, err := lc.Listen(context.Background(), "tcp", m.addr())
	if err != nil {
		t.Skipf("the port was taken: %v", err)
	}
	defer func() { _ = ln.Close() }()
	checks := make(chan struct{}, 8)
	go func() {
		for {
			c, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			_ = c.Close()
			checks <- struct{}{}
		}
	}()
	f.tun.health = time.Millisecond
	ctx, cancel := context.WithCancel(context.Background())
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		f.HealthLoop(ctx)
	}()
	for range 3 {
		<-checks
	}
	held, ready := f.ManifestsPublic(), f.readyState() // read while the loop runs: its end must not be what drops the hold
	cancel()
	<-ended
	if len(held) != 0 || ready != "waiting" {
		t.Fatalf("held = %v, ready = %s", held, ready)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), "stopped answering (a restarted Metro may serve a different project)") {
		t.Fatal("no drop event")
	}
}

func TestProxyHoldEvictsTheOldestOverBudget(t *testing.T) {
	f, dir := pxFront(t, "127.0.0.1:9", false)
	f.tun.maxVariants = 2
	clock := 1000.0
	f.now = func() time.Time { return time.Unix(0, int64(clock*1e9)) }
	body := []byte(`{"launchAsset":{"url":"http://h/x.bundle"}}`)
	for i := range 3 {
		clock++
		if f.storeManifest([]byte(fmt.Sprintf("/?v=%d", i)), headers{{k: "host", v: "h"}}, []byte("HTTP/1.1 200 OK"), body) == nil {
			t.Fatal("not stored")
		}
	}
	held := f.ManifestsPublic()
	if len(held) != 2 || held[0].Path != "/?v=1" || held[1].Path != "/?v=2" {
		t.Fatalf("held = %v", held)
	}
	if !strings.Contains(pxRead(t, filepath.Join(dir, "events.jsonl")), "evicted 1 oldest variant(s) (2 held, ") {
		t.Fatal("no eviction event")
	}
	if f.storeManifest([]byte("/"), headers{{k: "cookie", v: "c"}}, nil, body) != nil || f.storeManifest([]byte("/"), nil, nil, []byte(`{"a":1}`)) != nil {
		t.Fatal("an inadmissible answer was held")
	}
	clock += 601
	if n := f.pruneManifests(); n != 2 || f.readyState() != "waiting" {
		t.Fatalf("pruned %d, ready %s", n, f.readyState())
	}
}

func TestProxyStatsLineIsSorted(t *testing.T) {
	f, dir := pxFront(t, "127.0.0.1:9", false)
	f.Stats()
	log := pxRead(t, filepath.Join(dir, "front.log"))
	want := " stats dropped=0 errors=0 http=0 lines=0 passthrough_js=0 reload_sent=0 streamed=0 upstream_refused=0 ws_active=0 ws_frames=0 ws_open=0 ws_relayed=0\n"
	if !strings.HasSuffix(log, want) {
		t.Fatalf("log = %q", log)
	}
	if got := f.Reload(); got["ok"] != false || got["reload_sent"] != 0 || got["message_sockets"] != 0 {
		t.Fatalf("reload = %v", got)
	}
	if got := f.DevMenu(); got["ok"] != false || got["devmenu_sent"] != 0 || got["message_sockets"] != 0 {
		t.Fatalf("devmenu = %v", got)
	}
}

// A frame's declared length and shape are refused from the header alone: nothing of the payload is sent here, so a front
// that waited for it, or sized a buffer by the claim, would hang or grow.
func TestProxyOwnMessageSocketRefusesBigAndFragmentedFrames(t *testing.T) {
	huge := binary.BigEndian.AppendUint64([]byte{0x81, 0xff}, 1<<36)
	justOver := binary.BigEndian.AppendUint64([]byte{0x81, 0xff}, maxPackagerFrame+1)
	for _, test := range []struct {
		name  string
		frame []byte
		code  uint16
	}{
		{"64 GiB claim", huge, 1009},
		{"one byte over", justOver, 1009},
		{"first fragment", []byte{0x01, 0x80}, 1002},
		{"continuation", []byte{0x80, 0x80}, 1002},
	} {
		t.Run(test.name, func(t *testing.T) {
			m := newMetro(t)
			f, _ := pxFront(t, m.addr(), false)
			client, server := pxPair(t)
			done := make(chan struct{})
			go func() {
				defer close(done)
				f.Handle(server)
			}()
			if err := client.SetDeadline(time.Now().Add(10 * time.Second)); err != nil {
				t.Fatal(err)
			}
			if _, err := client.Write([]byte("GET /message HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: a2V5\r\n\r\n")); err != nil {
				t.Fatal(err)
			}
			r := bufio.NewReader(client)
			if _, _, ok, err := readHead(r); err != nil || !ok {
				t.Fatalf("head: %v", err)
			}
			var before, after runtime.MemStats
			runtime.ReadMemStats(&before)
			if _, err := client.Write(append(test.frame, 0, 0, 0, 0)); err != nil {
				t.Fatal(err)
			}
			closing := make([]byte, 4)
			if _, err := io.ReadFull(r, closing); err != nil || closing[0] != 0x88 || binary.BigEndian.Uint16(closing[2:]) != test.code {
				t.Fatalf("close = %x, %v; want code %d", closing, err, test.code)
			}
			<-done
			runtime.ReadMemStats(&after)
			if grew := after.TotalAlloc - before.TotalAlloc; grew > 8<<20 {
				t.Fatalf("refusing the frame allocated %d bytes", grew)
			}
		})
	}
}

// A reload waits for the app's bundle request to end on the bundle record's own changes: a request before the reload does not
// count, one after it does, and the wait ends the moment the request does.
func TestWaitBundleIsWokenByTheBundleRecord(t *testing.T) {
	ln := pxListen(t)
	f, _ := pxFront(t, ln.Addr().String(), false)
	old := f.newTrack("bundle", []byte("/old.bundle"))
	old.end("loaded", "")
	time.Sleep(10 * time.Millisecond) // the record's time is rounded to the millisecond: the old request is clearly before since
	since := f.clock()
	time.Sleep(10 * time.Millisecond)

	got := make(chan Answer, 1)
	go func() {
		status, done := f.WaitBundle(t.Context(), since)
		if !done {
			status = nil
		}
		got <- status
	}()
	select {
	case status := <-got:
		t.Fatalf("an old bundle ended the wait: %v", status)
	case <-time.After(50 * time.Millisecond):
	}
	fresh := f.newTrack("bundle", []byte("/fresh.bundle"))
	select {
	case status := <-got:
		t.Fatalf("a bundle still loading ended the wait: %v", status)
	case <-time.After(50 * time.Millisecond):
	}
	fresh.end("loaded", "")
	select {
	case status := <-got:
		bundle := pxMap(t, pxMap(t, status["app"])["bundle"])
		if bundle["state"] != "loaded" {
			t.Fatalf("status %v", status)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the end of the bundle request did not wake the wait")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 30*time.Millisecond)
	defer cancel()
	if _, done := f.WaitBundle(ctx, f.clock()+10); done {
		t.Fatal("a wait for a later bundle finished")
	}
}

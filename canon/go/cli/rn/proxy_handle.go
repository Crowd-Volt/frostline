package rn

import (
	"bytes"
	"net"
	"strconv"
	"time"
)

// handling is one device connection's state, for the error and final paths.
type handling struct {
	f     *Front
	conn  net.Conn
	track *track
	first []byte
}

// Handle serves ONE connection from the device and closes it at the end: a WebSocket goes to Metro when Metro takes the
// upgrade (else the front's own socket answers), an HTTP request is relayed to Metro, the app's manifest is answered
// from the hold when a copy fits, and the app's bundle streams through as it arrives.
func (f *Front) Handle(conn net.Conn) {
	h := &handling{f: f, conn: conn, first: []byte("?")}
	defer func() {
		if h.track != nil {
			h.track.end("failed", "the request ended without an answer")
		}
		_ = conn.Close()
	}()
	if err := h.serve(); err != nil {
		f.count(kv{k: "errors", v: 1})
		f.log("error "+latin1(h.first, 120)+" "+errString(err), false)
		if h.track != nil {
			h.track.end("failed", "the connection to the app ended first ("+strerror(err)+")", kv{k: "closed_by_app", v: true})
		}
	}
}

func isGetOrHead(first []byte) bool {
	method, _, _ := bytes.Cut(first, []byte(" "))
	return string(method) == "GET" || string(method) == "HEAD"
}

func (h *handling) serve() error {
	f, conn := h.f, h.conn
	head, rest, ok, err := readHead(conn)
	if err != nil {
		return err
	}
	if !ok {
		f.log("drop no-request bytes="+strconv.Itoa(len(rest)), false)
		return nil
	}
	lines := bytes.Split(head, crlf)
	h.first = lines[0]
	first := h.first
	var hdrs headers
	for _, l := range lines[1:] {
		k, v, _ := bytes.Cut(l, []byte(":"))
		hdrs.set(string(asciiLower(strip(k))), string(strip(v)))
	}
	path := requestPath(first, "")
	if bytes.HasPrefix(path, []byte("/__frostline/")) {
		_, err = conn.Write([]byte("HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"))
		return err
	}
	if upgrade, _ := hdrs.get("upgrade"); bytes.Contains(asciiLower([]byte(upgrade)), []byte("websocket")) {
		return h.serveWebSocket(head, rest, hdrs)
	}
	f.log("http-start "+latin1(first, 200), false)
	bare, _, _ := bytes.Cut(path, []byte("?"))
	if bytes.Contains(path, []byte(".bundle")) {
		h.track = f.newTrack("bundle", path)
	} else if string(bare) == "/" {
		h.track = f.newTrack("manifest", path)
	}
	manifest := h.track != nil && h.track.kind == "manifest" && isGetOrHead(first)
	if manifest && f.manifestServe(conn, first, hdrs) {
		h.track.end("loaded", "", kv{k: "status", v: 200}, kv{k: "from_manifest_copy", v: true})
		return nil
	}
	up, err := f.upstreamConnect(f.base, 600*time.Second)
	if err != nil {
		why := "nothing answers at " + f.UpstreamName() + " (" + strerror(err) + ")"
		if h.track != nil {
			h.track.end("failed", why)
		}
		f.refuse502(conn, why)
		return err
	}
	defer func() { _ = up.Close() }()
	if _, err := up.Write(append(requestHead(head), rest...)); err != nil {
		return err
	}
	if manifest {
		f.kickManifestFetch(path, hdrs)
		if f.manifestWaitFallback(conn, up, first, hdrs) {
			h.track.end("loaded", "", kv{k: "status", v: 200}, kv{k: "from_manifest_copy", v: true})
			return nil
		}
	}
	var upward relayCount
	upward.n.Store(int64(len(head) + 4 + len(rest)))
	done := make(chan struct{})
	go func() {
		defer close(done)
		relay(conn, up, &upward, f.clock)
	}()
	var got []byte
	for !bytes.Contains(got, crlf2) && len(got) < maxHead {
		chunk, err := recv(up, 1<<20)
		if err != nil {
			return err
		}
		if chunk == nil {
			break
		}
		got = append(got, chunk...)
	}
	h0head, _, _ := bytes.Cut(got, crlf2)
	h0 := asciiLower(h0head)
	chunked := isChunked(h0)
	js := bytes.Contains(h0, []byte("javascript")) || bytes.Contains(path, []byte(".bundle")) || bytes.Contains(path, []byte(".map"))
	if chunked && js && bytes.Contains(got, crlf2) {
		return h.stream(up, got, h0, &upward, done)
	}
	return h.buffered(up, got, hdrs, path, chunked, &upward, done)
}

func (h *handling) serveWebSocket(head, rest []byte, hdrs headers) error {
	f, first := h.f, h.first
	f.count(kv{k: "ws_open", v: 1}, kv{k: "ws_active", v: 1})
	f.log("ws open "+latin1(first, 200), false)
	if f.wsRelay(f.base, h.conn, head, rest, first) {
		f.count(kv{k: "ws_active", v: -1})
		return nil
	}
	frames, err := f.websocket(h.conn, first, hdrs, rest)
	f.count(kv{k: "ws_active", v: -1})
	if err != nil {
		return err
	}
	f.count(kv{k: "ws_frames", v: frames})
	f.log("ws close "+latin1(first, 120)+" frames="+strconv.Itoa(frames), false)
	return nil
}

// stream relays a real Metro's bundle (and its multipart progress) as it arrives, byte for byte.
func (h *handling) stream(up *upConn, got, h0 []byte, upward *relayCount, done <-chan struct{}) error {
	f, conn, t := h.f, h.conn, h.track
	sent, inner, found := 0, 0, false
	var tail []byte
	var gone, loopErr error
	for {
		if len(got) > 0 {
			if t != nil && !found {
				if i := bytes.Index(got, []byte("X-Http-Status: ")); i >= 0 {
					digits := got[i+15 : min(i+18, len(got))]
					if len(digits) > 0 && len(bytes.Trim(digits, "0123456789")) == 0 {
						inner, _ = strconv.Atoi(string(digits))
						found = true
					}
				}
			}
			if t != nil {
				tail = append(tail, got...)
				if len(tail) > 8192 {
					tail = append([]byte(nil), tail[len(tail)-8192:]...)
				}
			}
			if _, err := conn.Write(got); err != nil {
				gone, loopErr = err, err
				break
			}
			sent += len(got)
		}
		chunk, err := recv(up, 1<<20)
		if err != nil {
			loopErr = err
			break
		}
		if chunk == nil {
			break
		}
		got = chunk
	}
	_ = up.Close()
	if t != nil {
		code := inner
		if !found {
			code = httpStatus(h0)
		}
		ended := upward.endedAt()
		switch {
		case gone != nil || (ended != 0 && f.clock()-ended > 0.5):
			at := ended
			if at == 0 {
				at = f.clock()
			}
			t.end("failed", "the app closed the download after "+strconv.FormatFloat(at-t.t0, 'f', 1, 64)+
				" s, before Metro had finished it ("+strconv.Itoa(sent)+" bytes sent)", kv{k: "bytes", v: sent}, kv{k: "closed_by_app", v: true})
		case code == 200:
			t.end("loaded", "", kv{k: "bytes", v: sent}, kv{k: "status", v: 200})
		default:
			t.end("failed", "Metro answered "+statusText(code)+": "+metroErrorText(tail), kv{k: "bytes", v: sent}, kv{k: "status", v: statusValue(code)})
		}
	}
	if loopErr != nil {
		return loopErr
	}
	closeWrite(conn)
	joinWithin(done, 5*time.Second)
	f.count(kv{k: "http", v: 1}, kv{k: "passthrough_js", v: 1}, kv{k: "streamed", v: 1})
	f.log("http-upstream "+latin1(h.first, 120)+" bytes="+strconv.Itoa(sent), false)
	f.log("http "+latin1(h.first, 200)+" up="+strconv.FormatInt(upward.n.Load(), 10)+" down="+strconv.Itoa(sent)+" streamed", false)
	return nil
}

// buffered reads Metro's whole answer, de-chunks a complete chunked one, holds a complete manifest GET answer, and sends it.
func (h *handling) buffered(up *upConn, got []byte, hdrs headers, path []byte, chunked bool, upward *relayCount, done <-chan struct{}) error {
	f, conn, t, first := h.f, h.conn, h.track, h.first
	for {
		chunk, err := recv(up, 1<<20)
		if err != nil {
			return err
		}
		if chunk == nil {
			break
		}
		got = append(got, chunk...)
	}
	resp := got
	rhead, body, sep := bytes.Cut(resp, crlf2)
	framing := true
	if sep && chunked {
		if plain, ok := dechunk(body); ok {
			body = plain
			var kept [][]byte
			for _, l := range bytes.Split(rhead, crlf) {
				low := asciiLower(l)
				if !bytes.HasPrefix(low, []byte("transfer-encoding:")) && !bytes.HasPrefix(low, []byte("content-length:")) {
					kept = append(kept, l)
				}
			}
			rhead = bytes.Join(append(kept, []byte("Content-Length: "+strconv.Itoa(len(body)))), crlf)
			resp = append(append(append([]byte(nil), rhead...), crlf2...), body...)
		} else {
			framing = false // an incomplete chunked answer is served as received but never held
		}
	} else if sep {
		if n, ok := declaredLength(rhead); ok && int64(len(body)) != n {
			framing = false // a body shorter or longer than its Content-Length is truncated: never held
		}
	}
	method, _, _ := bytes.Cut(first, []byte(" "))
	if t != nil && t.kind == "manifest" && framing && sep && httpStatus(rhead) == 200 && len(body) > 0 && string(method) == "GET" {
		f.storeManifest(path, hdrs, rhead, body)
	}
	if sep {
		var ctype []byte
		for _, l := range bytes.Split(rhead, crlf)[1:] {
			if bytes.HasPrefix(asciiLower(l), []byte("content-type:")) {
				_, v, _ := bytes.Cut(l, []byte(":"))
				ctype = append(ctype, asciiLower(strip(v))...)
			}
		}
		if bytes.Contains(ctype, []byte("javascript")) || bytes.Contains(path, []byte(".bundle")) || bytes.Contains(path, []byte(".map")) {
			f.count(kv{k: "passthrough_js", v: 1})
		}
	}
	f.log("http-upstream "+latin1(first, 120)+" bytes="+strconv.Itoa(len(resp)), false)
	if t != nil {
		code := httpStatus(rhead)
		ended := upward.endedAt()
		switch {
		case code != 200:
			why := f.UpstreamName() + " closed the connection without an answer"
			if sep {
				why = "Metro answered " + statusText(code) + ": " + metroErrorText(body)
			}
			t.end("failed", why, kv{k: "status", v: statusValue(code)})
		case ended != 0 && f.clock()-ended > 0.5:
			t.end("failed", "the app closed the request after "+strconv.FormatFloat(ended-t.t0, 'f', 1, 64)+" s, before Metro had answered",
				kv{k: "closed_by_app", v: true})
		}
	}
	if _, err := conn.Write(resp); err != nil {
		return err
	}
	if bytes.Contains(path, []byte(".bundle")) && !bytes.Contains(path, []byte("role=")) && sep && len(body) > 0 &&
		bytes.Equal(nth(bytes.SplitN(rhead, []byte(" "), 3), 1), []byte("200")) {
		f.log("bundle-ok bytes="+strconv.Itoa(len(body)), false)
	}
	if t != nil {
		t.end("loaded", "", kv{k: "bytes", v: len(resp)}, kv{k: "status", v: 200})
	}
	closeWrite(conn)
	joinWithin(done, 5*time.Second)
	_ = up.Close()
	f.count(kv{k: "http", v: 1})
	f.log("http "+latin1(first, 200)+" up="+strconv.FormatInt(upward.n.Load(), 10)+" down="+strconv.Itoa(len(resp)), false)
	return nil
}

package rn

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"time"
)

// maxHead bounds a request or answer head.
const maxHead = 262144

var (
	crlf2 = []byte("\r\n\r\n")
	crlf  = []byte("\r\n")
)

// header is one request header as the front keeps it: the name lower-cased, the value stripped.
type header struct{ k, v string }

// headers are a request's headers in their first-seen order; a repeated name keeps the last value (a Python dict).
type headers []header

func (h headers) get(k string) (string, bool) {
	for _, e := range h {
		if e.k == k {
			return e.v, true
		}
	}
	return "", false
}

func (h headers) has(k string) bool {
	_, ok := h.get(k)
	return ok
}

func (h *headers) set(k, v string) {
	if h == nil {
		return
	}
	for i := range *h {
		if (*h)[i].k == k {
			(*h)[i].v = v
			return
		}
	}
	*h = append(*h, header{k: k, v: v})
}

// recv is socket.recv(n): nil at the end of the stream.
func recv(r io.Reader, n int) ([]byte, error) {
	buf := make([]byte, n)
	for {
		k, err := r.Read(buf)
		if k > 0 {
			return buf[:k], nil
		}
		if errors.Is(err, io.EOF) {
			return nil, nil
		}
		if err != nil {
			return nil, err
		}
	}
}

// readHead reads up to the blank line that ends a head: ok false when the stream ends first or the head is over maxHead
// (rest then holds what came).
func readHead(r io.Reader) (head, rest []byte, ok bool, err error) {
	var data []byte
	for !bytes.Contains(data, crlf2) {
		chunk, rerr := recv(r, 65536)
		if rerr != nil {
			return nil, data, false, rerr
		}
		if chunk == nil {
			return nil, data, false, nil
		}
		data = append(data, chunk...)
		if len(data) > maxHead {
			return nil, data, false, nil
		}
	}
	head, rest, _ = bytes.Cut(data, crlf2)
	return head, rest, true, nil
}

// recvExact reads until buf holds n bytes: ok false when the stream ends first.
func recvExact(r io.Reader, n int, buf []byte) ([]byte, bool, error) {
	for len(buf) < n {
		chunk, err := recv(r, 65536)
		if err != nil {
			return []byte{}, false, err
		}
		if chunk == nil {
			return []byte{}, false, nil
		}
		buf = append(buf, chunk...)
	}
	return buf, true, nil
}

// closeWrite is socket.shutdown(SHUT_WR) where the connection has one.
func closeWrite(c net.Conn) {
	if cw, ok := c.(interface{ CloseWrite() error }); ok {
		_ = cw.CloseWrite()
	}
}

// upConn is a connection to Metro with Python's per-call socket timeout (zero: none), and readability without reading.
type upConn struct {
	net.Conn
	pendErr error
	pending []byte
	timeout time.Duration
}

func (u *upConn) Read(p []byte) (int, error) {
	if len(u.pending) > 0 {
		n := copy(p, u.pending)
		u.pending = u.pending[n:]
		return n, nil
	}
	if u.pendErr != nil {
		err := u.pendErr
		u.pendErr = nil
		return 0, err
	}
	u.deadline(u.SetReadDeadline)
	return u.Conn.Read(p)
}

func (u *upConn) Write(p []byte) (int, error) {
	u.deadline(u.SetWriteDeadline)
	return u.Conn.Write(p)
}

func (u *upConn) deadline(set func(time.Time) error) {
	if u.timeout > 0 {
		_ = set(time.Now().Add(u.timeout))
	} else {
		_ = set(time.Time{})
	}
}

// CloseWrite ends the front's side of the stream.
func (u *upConn) CloseWrite() error {
	closeWrite(u.Conn)
	return nil
}

// readable is select([up], [], [], wait): true once Metro has sent something or closed.
func (u *upConn) readable(wait time.Duration) bool {
	if len(u.pending) > 0 || u.pendErr != nil {
		return true
	}
	_ = u.SetReadDeadline(time.Now().Add(wait))
	buf := make([]byte, 65536)
	n, err := u.Conn.Read(buf)
	if n > 0 {
		u.pending = buf[:n]
	}
	switch {
	case err == nil:
		return true
	case isTimeout(err):
		return n > 0 // nothing yet when the wait ran out empty
	default:
		u.pendErr = err
		return true
	}
}

// upstreamConnect connects to Metro (10 s to connect, then timeout per call). On Linux the packager must run as this
// account: a socket the kernel does not name, or names for another account, is closed before use.
func (f *Front) upstreamConnect(ctx context.Context, timeout time.Duration) (*upConn, error) {
	d := net.Dialer{Timeout: 10 * time.Second}
	c, err := d.DialContext(ctx, "tcp", net.JoinHostPort(f.upstreamHost, strconv.Itoa(f.upstreamPort)))
	if err == nil && f.peerUID != nil {
		if uid, ok := f.peerUID(c); !ok || int(uid) != os.Getuid() {
			_ = c.Close()
			err = errPackagerOwner
		}
	}
	if err != nil {
		f.noteUpstream(false, strerror(err))
		return nil, err
	}
	f.noteUpstream(true, "")
	return &upConn{Conn: c, timeout: timeout}, nil
}

// httpStatus is the status code of an answer head, 0 when it has none.
func httpStatus(head []byte) int {
	first, _, _ := bytes.Cut(head, crlf)
	parts := bytes.Split(first, []byte(" "))
	if len(parts) < 2 {
		return 0
	}
	n, ok := pyInt(parts[1], 10)
	if !ok || n > 1<<31 || n < -(1<<31) {
		return 0
	}
	return int(n)
}

// isChunked is whether a lower-cased head's first Transfer-Encoding line names chunked.
func isChunked(lower []byte) bool {
	_, after, found := bytes.Cut(lower, []byte("transfer-encoding:"))
	if !found {
		return false
	}
	line, _, _ := bytes.Cut(after, crlf)
	return bytes.Contains(line, []byte("chunked"))
}

// declaredLength is the first Content-Length line's value, ok false when there is none or it does not parse.
func declaredLength(head []byte) (int64, bool) {
	lines := bytes.Split(head, crlf)
	for _, l := range lines[1:] {
		if bytes.HasPrefix(asciiLower(l), []byte("content-length:")) {
			_, v, _ := bytes.Cut(l, []byte(":"))
			return pyInt(v, 10)
		}
	}
	return 0, false
}

// getResult is upstream_get's answer: body nil when on_data took it or the framing was not complete.
type getResult struct {
	head   []byte
	body   []byte
	status int
}

// upstreamGet is GET path from Metro. host is the Host header to send (a "host" pair in hdrs never doubles it); onData,
// when set, takes the body as it arrives. A buffered body comes back only when its framing is complete: over maxBytes
// (<0: no cap), a chunked stream without its terminator or with trailing bytes, or a body other than its Content-Length
// all give a nil body.
func (f *Front) upstreamGet(ctx context.Context, path []byte, hdrs headers, timeout time.Duration, onData func([]byte) error, host string, maxBytes int) (getResult, error) {
	up, err := f.upstreamConnect(ctx, timeout)
	if err != nil {
		return getResult{}, err
	}
	stop := context.AfterFunc(ctx, func() { _ = up.Close() })
	defer stop()
	defer func() { _ = up.Close() }()
	if host == "" {
		host = f.UpstreamName()
	}
	var req bytes.Buffer
	req.WriteString("GET ")
	req.Write(path)
	req.WriteString(" HTTP/1.1\r\nHost: " + host + "\r\n")
	for _, h := range hdrs {
		if h.k != "host" {
			req.WriteString(h.k + ": " + h.v + "\r\n")
		}
	}
	req.WriteString("Connection: close\r\n\r\n")
	if _, err := up.Write(req.Bytes()); err != nil {
		return getResult{}, err
	}
	var got []byte
	for !bytes.Contains(got, crlf2) && len(got) < maxHead {
		chunk, rerr := recv(up, 1<<20)
		if rerr != nil {
			return getResult{}, rerr
		}
		if chunk == nil {
			break
		}
		got = append(got, chunk...)
	}
	head, body, _ := bytes.Cut(got, crlf2)
	res := getResult{head: head, status: httpStatus(head)}
	if onData != nil {
		if err := onData(body); err != nil {
			return getResult{}, err
		}
	}
	all := append([]byte{}, body...)
	for {
		chunk, rerr := recv(up, 1<<20)
		if rerr != nil {
			return getResult{}, rerr
		}
		if chunk == nil {
			break
		}
		if onData != nil {
			if err := onData(chunk); err != nil {
				return getResult{}, err
			}
			continue
		}
		all = append(all, chunk...)
		if maxBytes >= 0 && len(all) > maxBytes {
			return res, nil
		}
	}
	if onData != nil {
		return res, nil
	}
	if isChunked(asciiLower(head)) {
		plain, ok := dechunk(all)
		if !ok {
			return res, nil
		}
		all = plain
	} else if n, ok := declaredLength(head); ok && int64(len(all)) != n {
		return res, nil
	}
	if all == nil {
		all = []byte{}
	}
	res.body = all
	return res, nil
}

// dechunk is the payload of a COMPLETE chunked body: every chunk's data is followed by its CRLF, the zero chunk by the
// trailer section's blank line (trailers are consumed and not replayed), and nothing is left over.
func dechunk(body []byte) ([]byte, bool) {
	out, off := []byte{}, 0
	if body == nil {
		body = []byte{}
	}
	for {
		end := bytes.Index(body[off:], crlf)
		if end < 0 {
			return nil, false
		}
		end += off
		field, _, _ := bytes.Cut(body[off:end], []byte(";"))
		size, ok := pyInt(field, 16)
		if !ok || size < 0 {
			return nil, false
		}
		off = end + 2
		if size == 0 {
			for {
				e := bytes.Index(body[off:], crlf)
				if e < 0 {
					return nil, false
				}
				e += off
				if e == off {
					return out, e+2 == len(body)
				}
				off = e + 2
			}
		}
		if size > int64(len(body)) || off+int(size)+2 > len(body) || !bytes.Equal(body[off+int(size):off+int(size)+2], crlf) {
			return nil, false
		}
		out = append(out, body[off:off+int(size)]...)
		off += int(size) + 2
	}
}

// requestHead is the request as sent upstream: the same lines, with Connection: close (Metro then ends the answer by
// closing, so nothing waits for its keep-alive).
func requestHead(head []byte) []byte {
	var out [][]byte
	for _, l := range bytes.Split(head, crlf) {
		low := asciiLower(l)
		if bytes.HasPrefix(low, []byte("connection:")) || bytes.HasPrefix(low, []byte("keep-alive:")) || bytes.HasPrefix(low, []byte("proxy-connection:")) {
			continue
		}
		out = append(out, l)
	}
	out = append(out, []byte("Connection: close"))
	return append(bytes.Join(out, crlf), crlf2...)
}

// Upstream is one /status check of Metro.
type Upstream struct {
	Packager  *bool  `json:"packager,omitempty"`
	Name      string `json:"upstream"`
	Error     string `json:"error"`
	Status    string `json:"status"`
	Answering bool   `json:"answering"`
}

// CheckUpstream asks Metro GET /status once: is it there now.
func (f *Front) CheckUpstream() Upstream {
	return f.checkUpstream(f.base)
}

func (f *Front) checkUpstream(ctx context.Context) Upstream {
	out := Upstream{Name: f.UpstreamName()}
	up, err := f.upstreamConnect(ctx, 5*time.Second)
	if err != nil {
		out.Error = "nothing answers at " + f.UpstreamName() + " (" + strerror(err) + ")"
		return out
	}
	defer func() { _ = up.Close() }()
	if _, err := up.Write([]byte("GET /status HTTP/1.1\r\nHost: " + f.UpstreamName() + "\r\nConnection: close\r\n\r\n")); err != nil {
		out.Error = f.UpstreamName() + " did not answer (" + strerror(err) + ")"
		return out
	}
	var data []byte
	for len(data) < 4096 {
		chunk, rerr := recv(up, 4096)
		if rerr != nil {
			out.Error = f.UpstreamName() + " did not answer (" + strerror(rerr) + ")"
			return out
		}
		if chunk == nil {
			break
		}
		data = append(data, chunk...)
	}
	first, _, _ := bytes.Cut(data, crlf)
	out.Status = cut(latin1(first, -1), 80)
	out.Answering = bytes.HasPrefix(data, []byte("HTTP/"))
	packager := bytes.Contains(data, []byte("packager-status:running"))
	out.Packager = &packager
	if !out.Answering {
		out.Error = f.UpstreamName() + " accepted the connection but did not answer HTTP"
	}
	return out
}

// refuse502 tells the app why nothing answered.
func (f *Front) refuse502(conn net.Conn, why string) {
	body := "Frostline Metro front: " + why + ". Start Metro there (npx expo start --dev-client --port " + strconv.Itoa(f.upstreamPort) +
		"), or launch with the address Metro really listens on: frostline rn up APP --port PORT\n"
	_, _ = conn.Write([]byte("HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: " +
		strconv.Itoa(len(body)) + "\r\n\r\n" + body))
}

// errorBodyMax is how much of an answer's end is kept for its error: Metro's {"type", "message"} with the code frame and the stack, MEASURED at
// 8,534 bytes for a module that is not there.
const errorBodyMax = 64 << 10

// unresolvedModule is the type of an error whose sentence ("Unable to resolve module ../ui/shape from ...") needs no name before it.
const unresolvedModule = "UnableToResolveError"

// metroSaid is an error answer of Metro in one line that begins with what is wrong.
func metroSaid(code int, body []byte, what string) string {
	said := "Metro answered " + statusText(code) + what
	if why := strings.TrimRight(metroErrorText(body), ".: "); why != "" {
		return why + " (" + said + ")"
	}
	return said
}

// metroErrorText is Metro's own sentence from an error answer (JSON {"type", "message"}), or the first line of the body.
func metroErrorText(body []byte) string {
	if len(body) > errorBodyMax {
		body = body[len(body)-errorBodyMax:]
	}
	text := decodeUTF8(body)
	i := strings.Index(text, `{"`)
	for i >= 0 {
		s := text[i:]
		cand := s + "}"
		if j := strings.LastIndex(s, "}"); j >= 0 {
			cand = s[:j] + "}"
		}
		if v, err := loads(cand); err == nil {
			if d, ok := v.(*odict); ok && truthy(d.get("message")) {
				msg, _, _ := strings.Cut(ansiRE.ReplaceAllString(pyFormat(d.get("message")), ""), "\n\n")
				msg = pyJoinFields(msg)
				if kind := pyFormat(d.get("type")); truthy(d.get("type")) && kind != unresolvedModule {
					msg = kind + ": " + msg
				}
				return cut(msg, 400)
			}
		}
		next := strings.Index(text[i+1:], `{"`)
		if next < 0 {
			break
		}
		i += 1 + next
	}
	return cut(pyJoinFields(text), 300)
}

// track is the life of one manifest or bundle request of the app, for the control status and the events file.
type track struct {
	f    *Front
	rec  *odict
	kind string
	t0   float64
	open bool
}

func (f *Front) newTrack(kind string, path []byte) *track {
	t := &track{f: f, kind: kind, open: true, t0: f.clock()}
	t.rec = newOdict(kv{k: "state", v: "loading"}, kv{k: "path", v: latin1(path, 400)}, kv{k: "started", v: pyRound(t.t0, 3)})
	var pw string
	f.logMu.Lock()
	if kind == "bundle" {
		f.app.bundle = t.rec
		f.app.bundleActive++
		if f.metroEnd != nil && !strings.Contains(t.rec.str("path"), "modulesOnly=true") { // the app's own first file, not a page that it loads later
			f.loadedFrom = f.metroEnd()
		}
		f.noteBundle(string(path))
		f.pulseBundle()
		pw = f.app.prewarm.str("path")
	} else {
		f.app.manifest = t.rec
	}
	f.logMu.Unlock()
	if kind == "bundle" && pw != "" && pw != t.rec.str("path") {
		f.event("warn", "the app asked Metro for a bundle variant that is not the one its manifest names (prewarmed: "+cut(pw, 300)+
			"; asked: "+cut(t.rec.str("path"), 300)+"): this one may be cold")
	}
	return t
}

func (t *track) end(state, errText string, extra ...kv) {
	if !t.open {
		return
	}
	t.open = false
	secs := pyRound(t.f.clock()-t.t0, 1)
	t.f.logMu.Lock()
	t.rec.set("state", state)
	t.rec.set("seconds", secs)
	t.rec.update(extra...)
	if errText != "" {
		t.rec.set("error", errText)
	}
	if t.kind == "bundle" {
		t.f.app.bundleActive--
	}
	t.f.pulseBundle()
	t.f.logMu.Unlock()
	what := "the manifest"
	if t.kind == "bundle" {
		what = "the JavaScript bundle"
	}
	if state == "loaded" {
		if t.kind == "bundle" {
			n := 0
			for _, p := range extra {
				if p.k == "bytes" {
					n, _ = p.v.(int)
				}
			}
			t.f.event("info", "the app loaded the JavaScript bundle from Metro at "+t.f.UpstreamName()+" ("+strconv.Itoa(n)+" bytes in "+
				strconv.FormatFloat(float64(secs), 'f', 1, 64)+" s)")
		}
		return
	}
	why := errText
	if why == "" {
		why = state
	}
	t.f.event("error", "the app did not get "+what+" from Metro at "+t.f.UpstreamName()+": "+why)
}

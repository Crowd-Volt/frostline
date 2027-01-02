package devicehub

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"strings"
	"time"

	"frostline/domain/lazyre"
)

// Request limits.
const (
	maxBody        = 64 << 10
	maxHeaderBytes = 16 << 10
	headerTimeout  = 3 * time.Second
	bodyTimeout    = 10 * time.Second
	idleTimeout    = 2 * time.Minute
	callTimeout    = 2 * time.Minute
)

// verbCall runs one verb on a device ("" for none) and returns its JSON output and exit code.
type verbCall func(ctx context.Context, device, verb string, args any) ([]byte, int, error)

type connKey struct{}

// server is the hub's HTTP face.
type server struct {
	call    verbCall
	devices *deviceList
	live    *sessions
	admit   func(net.Conn) error
	refused func(error)
	trace   func(string, ...any)
	now     func() time.Time
	token   string
	host    string // 127.0.0.1:PORT, the only Host accepted
	// holdIdle and holdRenew are a panel's hold's timings (drive.go); tests shorten them.
	holdIdle  time.Duration
	holdRenew time.Duration
}

func (s *server) httpServer() *http.Server {
	// No ReadTimeout or WriteTimeout: they would end picture streams and sockets. Headers have headerTimeout, a body
	// has bodyTimeout (readBody), a picture write writeWithin, and a socket wsSilence.
	return &http.Server{Handler: s, MaxHeaderBytes: maxHeaderBytes, ReadHeaderTimeout: headerTimeout, IdleTimeout: idleTimeout,
		ConnContext: func(ctx context.Context, c net.Conn) context.Context { return context.WithValue(ctx, connKey{}, c) }}
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	body, _ := json.Marshal(value)
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_, _ = w.Write(body)
}

func refuse(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Connection", "close")
	writeJSON(w, status, map[string]any{"ok": false, "error": message})
}

var helperStream = lazyre.New(`^/vendor/serve-sim/helper/([^/]{1,128})/stream\.(avcc|mjpeg)$`)

func (s *server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	conn, _ := r.Context().Value(connKey{}).(net.Conn)
	if conn == nil {
		refuse(w, http.StatusForbidden, "this process may not use the hub")
		return
	}
	if err := s.admit(conn); err != nil { // again per request: the holders of a kept-alive connection can change
		s.refused(err)
		refuse(w, http.StatusForbidden, "this process may not use the hub")
		return
	}
	if problem, status := s.guard(r); problem != "" {
		refuse(w, status, problem)
		return
	}
	if r.URL.Path == "/readyz" && r.Method == http.MethodGet {
		writeJSON(w, http.StatusOK, map[string]any{"ok": true})
		return
	}
	if !s.authorized(r.Header) {
		refuse(w, http.StatusUnauthorized, "the hub's token is required as Authorization: Bearer")
		return
	}
	s.route(w, r)
}

// guard refuses what no client of the hub sends: another Host, a preflight, a foreign Origin, a token in the URL.
func (s *server) guard(r *http.Request) (string, int) {
	switch origin := r.Header.Get("Origin"); {
	case r.Host != s.host:
		return "use the hub's own address: http://" + s.host, http.StatusMisdirectedRequest
	case r.Method == http.MethodOptions:
		return "the hub answers no preflight", http.StatusMethodNotAllowed
	case len(r.Header.Values("Origin")) > 1 || (origin != "" && origin != "http://"+s.host):
		return "browser requests from other origins are refused", http.StatusForbidden
	case r.URL.Query().Has("token") || r.URL.Query().Has("access_token"):
		return "send the token as Authorization: Bearer, never in the URL", http.StatusBadRequest
	}
	return "", 0
}

// authorized checks Authorization: Bearer against the token in constant time; exactly one header must be sent.
func (s *server) authorized(h http.Header) bool {
	values := h.Values("Authorization")
	if len(values) != 1 {
		return false
	}
	token, ok := strings.CutPrefix(values[0], "Bearer ")
	return ok && subtle.ConstantTimeCompare([]byte(token), []byte(s.token)) == 1
}

func (s *server) route(w http.ResponseWriter, r *http.Request) {
	path, get, post := r.URL.Path, r.Method == http.MethodGet, r.Method == http.MethodPost
	switch {
	case path == "/api/devices" && get:
		s.listDevices(w, r)
	case path == "/api/devices/boot" && post:
		s.start(w, r, "id")
	case path == "/vendor/serve-sim/grid/api/start" && post:
		s.start(w, r, "udid")
	case path == "/api/devices/shutdown" && post:
		s.shutdown(w, r, "id")
	case path == "/vendor/serve-sim/grid/api/shutdown" && post:
		s.shutdown(w, r, "udid")
	case path == "/vendor/serve-sim/api/screenshot" && post:
		s.screenshot(w, r)
	case path == "/vendor/serve-sim/helper/ws" && get:
		s.socket(w, r)
	case helperStream.MatchString(path) && get:
		m := helperStream.FindStringSubmatch(path)
		s.stream(w, r, m[1], m[2])
	default: // /api/devices/ws and everything serve-sim has that the hub does not
		refuse(w, http.StatusNotFound, "the hub has no such route")
	}
}

func (s *server) listDevices(w http.ResponseWriter, r *http.Request) {
	rows, err := s.devices.list(r.Context(), true)
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"simulators": []any{}, "emulators": []any{},
			"errors": []any{map[string]any{"message": "frostline device list failed", "error": err.Error()}}})
		return
	}
	simulators := make([]any, 0, len(rows))
	for _, d := range rows {
		simulators = append(simulators, map[string]any{"id": d.ID, "name": d.Name, "version": d.Type, "platform": "ios",
			"booted": d.Running, "physical": false})
	}
	writeJSON(w, http.StatusOK, map[string]any{"simulators": simulators, "emulators": []any{}, "errors": []any{}})
}

// readBody reads a JSON body of at most maxBody bytes within bodyTimeout into the string fields named.
func readBody(w http.ResponseWriter, r *http.Request) (map[string]any, bool) {
	_ = http.NewResponseController(w).SetReadDeadline(time.Now().Add(bodyTimeout))
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBody))
	var body map[string]any
	if err != nil || json.Unmarshal(raw, &body) != nil {
		refuse(w, http.StatusBadRequest, "the body must be a JSON object of at most 64 KiB")
		return nil, false
	}
	return body, true
}

func (s *server) bodyDevice(w http.ResponseWriter, r *http.Request, field string) (device, bool) {
	body, ok := readBody(w, r)
	if !ok {
		return device{}, false
	}
	key, _ := body[field].(string)
	if platform, _ := body["platform"].(string); platform != "" && platform != "ios" {
		writeJSON(w, http.StatusOK, map[string]any{"ok": false, "error": "the hub serves iOS devices only"})
		return device{}, false
	}
	d, err := s.devices.find(r.Context(), key)
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"ok": false, "error": err.Error()})
		return device{}, false
	}
	return d, true
}

// start answers boot and the grid's start: the hub starts no device, so it answers ok for a device that runs.
func (s *server) start(w http.ResponseWriter, r *http.Request, field string) {
	if d, ok := s.bodyDevice(w, r, field); ok {
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "id": d.ID})
	}
}

// shutdown ends the device's session: `frostline --device NAME down`.
func (s *server) shutdown(w http.ResponseWriter, r *http.Request, field string) {
	d, ok := s.bodyDevice(w, r, field)
	if !ok {
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), callTimeout)
	defer cancel()
	out, code, err := s.call(ctx, d.Name, "down", map[string]any{})
	if err == nil && code != 0 {
		err = verbFailure(out)
	}
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"ok": false, "error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "id": d.ID})
}

// verbFailure is a failed verb's own message.
func verbFailure(out []byte) error {
	var f struct {
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	_ = json.Unmarshal(out, &f)
	if f.Message == "" {
		f.Message = "the device refused the command"
	}
	return errors.New(f.Message)
}

// screenshot is `look --image` as a PNG.
func (s *server) screenshot(w http.ResponseWriter, r *http.Request) {
	d, err := s.devices.find(r.Context(), r.URL.Query().Get("device"))
	if err != nil {
		refuse(w, http.StatusNotFound, err.Error())
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), callTimeout)
	defer cancel()
	out, code, err := s.call(ctx, d.Name, "look", map[string]any{"image": true, "labels": 0})
	if err == nil && code != 0 {
		err = verbFailure(out)
	}
	var reply struct {
		Image []byte `json:"image_b64"`
	}
	if err == nil && (json.Unmarshal(out, &reply) != nil || len(reply.Image) == 0) {
		err = errors.New("the device returned no screenshot")
	}
	if err != nil {
		refuse(w, http.StatusBadGateway, err.Error())
		return
	}
	w.Header().Set("Content-Type", "image/png")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(reply.Image)
}

// responsePeer writes a picture stream to an HTTP response.
type responsePeer struct {
	w  http.ResponseWriter
	rc *http.ResponseController
}

func (p *responsePeer) write(b []byte) error {
	_ = p.rc.SetWriteDeadline(time.Now().Add(writeWithin))
	if _, err := p.w.Write(b); err != nil {
		return err
	}
	return p.rc.Flush()
}

// stream serves stream.avcc (seed messages) or stream.mjpeg from the device's live session.
func (s *server) stream(w http.ResponseWriter, r *http.Request, key, kind string) {
	d, err := s.devices.find(r.Context(), key)
	if err != nil {
		refuse(w, http.StatusNotFound, err.Error())
		return
	}
	session, leave := s.live.join(r.Context(), d.Name)
	defer leave()
	if !session.addStream(maxStreams) {
		refuse(w, http.StatusTooManyRequests, "this device already has 4 picture streams")
		return
	}
	defer session.dropStream()
	encode, end := mjpegPart, []byte(nil)
	w.Header().Set("Content-Type", "multipart/x-mixed-replace; boundary="+mjpegBoundary)
	if kind == "avcc" {
		encode = func(jpeg []byte) []byte { return avccMessage(kindSeed, jpeg) }
		end = avccMessage(kindEnd, nil)
		w.Header().Set("Content-Type", "application/octet-stream")
	}
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(http.StatusOK)
	peer := &responsePeer{w: w, rc: http.NewResponseController(w)}
	_ = peer.rc.Flush()
	_ = pictures(r.Context(), session, peer, encode, end)
}

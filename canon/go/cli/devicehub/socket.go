package devicehub

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net/http"
	"sync"
	"time"

	"frostline/internal/sampler"
)

// homeSeconds is how long Home keeps the app in the background.
const homeSeconds = 2.0

// serve-sim helper socket tags.
const (
	msgTouch       = 0x03
	msgButton      = 0x04
	msgKey         = 0x06
	msgOrientation = 0x07
	tagScreen      = 0x82
	tagAdmitted    = 0x83
)

// helper is one helper socket: its device, its screen and its keyboard. Calls (Home, rotate) run one at a time, after
// the socket's reader, and at most 4 wait.
type helper struct {
	keys     keyboard
	ws       *wsConn
	session  *session
	server   *server
	calls    chan func()
	keyTimer *time.Timer
	screen   screen
	touch    touch
	device   device
	sentW    int
	sentH    int
	mu       sync.Mutex
}

// socket serves /vendor/serve-sim/helper/ws?device=ID: input admitted (131) and the screen (130) when it opens, the
// screen again when its size or orientation changes, and touches, keys, buttons and orientation from the client.
func (s *server) socket(w http.ResponseWriter, r *http.Request) {
	d, err := s.devices.find(r.Context(), r.URL.Query().Get("device"))
	if err != nil {
		refuse(w, http.StatusNotFound, err.Error())
		return
	}
	ws, err := upgrade(w, r)
	if err != nil {
		if errors.Is(err, errNotWebSocket) {
			refuse(w, http.StatusBadRequest, err.Error())
		}
		return
	}
	defer ws.close()
	session, leave := s.live.join(r.Context(), d.Name)
	defer leave()
	h := &helper{ws: ws, session: session, server: s, device: d, calls: make(chan func(), 4),
		screen: screen{w: float64(d.Width), h: float64(d.Height), orientation: "portrait"}}
	defer h.stopKeys()
	ctx, cancel := context.WithCancel(context.WithoutCancel(r.Context()))
	defer cancel()
	go h.runCalls(ctx)
	if ws.writeFrame(opBinary, []byte{tagAdmitted}) != nil || h.sendScreen(true) != nil {
		return
	}
	go h.watch(ctx)
	for {
		msg, err := ws.readMessage()
		if err != nil {
			return
		}
		if len(msg) > 0 {
			h.onMessage(ctx, msg[0], msg[1:])
		}
	}
}

// sendScreen writes 130 with the frame's size in pixels and the orientation, when they changed or force is set.
func (h *helper) sendScreen(force bool) error {
	h.mu.Lock()
	if f, _, _ := h.session.newest(); f.w > 0 && f.h > 0 {
		h.screen.w, h.screen.h = float64(f.w), float64(f.h)
	}
	width := int(math.Round(h.screen.w * h.device.Scale))
	height := int(math.Round(h.screen.h * h.device.Scale))
	if !force && width == h.sentW && height == h.sentH {
		h.mu.Unlock()
		return nil
	}
	h.sentW, h.sentH = width, height
	body, _ := json.Marshal(map[string]any{"width": width, "height": height, "orientation": h.screen.orientation})
	h.mu.Unlock()
	return h.ws.writeFrame(opBinary, append([]byte{tagScreen}, body...))
}

// watch sends the screen again when a frame's size changes, until ctx ends; a heartbeat pings the client every wsPing.
func (h *helper) watch(ctx context.Context) {
	go sampler.Heartbeat(ctx, sampler.Keepalive, wsPing, func() { _ = h.ws.writeFrame(opPing, nil) })
	for {
		_, changed, ended := h.session.newest()
		if ended {
			h.ws.close() // the device is gone: T3 Code reconnects and finds it so
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-h.session.ended:
		case <-changed:
			if h.sendScreen(false) != nil {
				return
			}
		}
	}
}

func (h *helper) runCalls(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		case call := <-h.calls:
			call()
		}
	}
}

// onMessage maps one client message. A message the hub cannot use is skipped: the socket goes on.
func (h *helper) onMessage(ctx context.Context, tag byte, body []byte) {
	now := h.server.now()
	switch tag {
	case msgTouch:
		h.mu.Lock()
		line := h.touch.onTouch(body, h.screen, now)
		h.mu.Unlock()
		if line != nil {
			h.flushKeys()
			h.send(line, true, now)
		}
	case msgKey:
		h.mu.Lock()
		lines := h.keys.onKey(body)
		pending := h.keys.pending.Len() > 0
		if h.keyTimer != nil {
			h.keyTimer.Stop()
		}
		if pending {
			h.keyTimer = time.AfterFunc(typePause, h.flushKeys)
		}
		h.mu.Unlock()
		for _, line := range lines {
			h.send(line, false, now)
		}
	case msgButton:
		var m struct {
			Button string `json:"button"`
		}
		if json.Unmarshal(body, &m) == nil && m.Button == "home" {
			h.flushKeys()
			// A Frostline device runs one app and has no home screen: Home sends the app to the background and brings it
			// back, which is what the button tests, instead of leaving a still screen the panel cannot bring back.
			h.queue(ctx, "device home", map[string]any{"seconds": homeSeconds}, nil)
		}
	case msgOrientation:
		var m struct {
			Orientation string `json:"orientation"`
		}
		if json.Unmarshal(body, &m) != nil {
			return
		}
		if name, ok := rotateNames[m.Orientation]; ok {
			h.queue(ctx, "device rotate", map[string]any{"orientation": name}, func() {
				h.mu.Lock()
				h.screen.orientation = m.Orientation
				h.mu.Unlock()
				_ = h.sendScreen(true)
			})
		}
	}
}

// flushKeys sends the characters collected so far.
func (h *helper) flushKeys() {
	h.mu.Lock()
	lines := h.keys.flush()
	h.mu.Unlock()
	for _, line := range lines {
		h.send(line, false, h.server.now())
	}
}

// send queues one live line. Its kind is traced, never its text.
func (h *helper) send(line *liveLine, touch bool, now time.Time) {
	if !h.session.send(line.encode(), touch, now) {
		h.server.trace("a %s for %s was dropped: the device's input queue is full or its session ended", line.Kind, h.device.Name)
	}
}

// queue runs a device verb after the ones before it; done runs when it succeeds. A full queue drops the call.
func (h *helper) queue(ctx context.Context, verb string, args map[string]any, done func()) {
	call := func() {
		callCtx, cancel := context.WithTimeout(ctx, callTimeout)
		defer cancel()
		out, code, err := h.server.call(callCtx, h.device.Name, verb, args)
		if err == nil && code != 0 {
			err = verbFailure(out)
		}
		if err != nil {
			h.server.trace("%s on %s failed: %v", verb, h.device.Name, err)
			return
		}
		if done != nil {
			done()
		}
	}
	select {
	case h.calls <- call:
	default:
		h.server.trace("%s on %s was dropped: 4 calls are already waiting", verb, h.device.Name)
	}
}

// stopKeys drops text still waiting for its pause when the socket closes: a closed panel sends nothing more.
func (h *helper) stopKeys() {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.keyTimer != nil {
		h.keyTimer.Stop()
	}
	h.keys.pending.Reset()
}

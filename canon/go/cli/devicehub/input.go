package devicehub

import (
	"encoding/json"
	"math"
	"strings"
	"time"
)

// Input mapping limits, matching what `live` takes on stdin.
const (
	maxTouchMS    = 20000 // live's longest touch
	maxHoldMS     = 10000 // live's longest tap hold
	minSampleMS   = 16    // a touch is thinned to one sample per frame
	maxSamples    = maxTouchMS / minSampleMS
	tapSlopPoints = 8 // a touch that moves less than this is a tap
	maxTypeChars  = 200
	typePause     = 120 * time.Millisecond
)

// orientation names: T3 Code's (serve-sim's) and `device rotate`'s.
var rotateNames = map[string]string{"portrait": "portrait", "portrait_upside_down": "upside-down",
	"landscape_left": "landscape-left", "landscape_right": "landscape-right"}

// screen is what a touch is measured against: the frame's size in points and the interface orientation.
type screen struct {
	orientation string
	w           float64
	h           float64
}

// point turns T3 Code's touch, a fraction of the frame (0..1), into live's interface points. T3 Code sends a rotated
// device's touch in the raw portrait frame when the frame is taller than wide; the interface point is then the
// display point turned, as model.Geometry.InterfacePoint does.
func (s screen) point(fx, fy float64) (x, y float64) {
	fx, fy = clamp01(fx), clamp01(fy)
	dx, dy := fx*s.w, fy*s.h
	if s.w > s.h {
		return dx, dy
	}
	switch s.orientation {
	case "landscape_right":
		return dy, s.w - dx
	case "landscape_left":
		return s.h - dy, dx
	case "portrait_upside_down":
		return s.w - dx, s.h - dy
	}
	return dx, dy
}

func clamp01(v float64) float64 {
	if math.IsNaN(v) {
		return 0
	}
	return min(max(v, 0), 1)
}

// sample is one point of a touch, ms after it began.
type sample struct{ ms, x, y float64 }

// touch collects one finger from begin to end. It is played whole at end: live takes a gesture per line.
type touch struct {
	start   time.Time
	samples []sample
	active  bool
}

// touchMessage is T3 Code's 0x03 message.
type touchMessage struct {
	X    *float64 `json:"x"`
	Y    *float64 `json:"y"`
	Type string   `json:"type"`
}

// liveLine is one line of live's stdin. Text is a secret: it is never logged.
type liveLine struct {
	X       *float64       `json:"x,omitempty"`
	Y       *float64       `json:"y,omitempty"`
	HoldMS  *float64       `json:"hold_ms,omitempty"`
	Kind    string         `json:"kind"`
	Text    string         `json:"text,omitempty"`
	Name    string         `json:"name,omitempty"`
	Owner   string         `json:"owner,omitempty"` // the panel's hold id: live sends the line only while it holds the device
	Fingers [][][3]float64 `json:"fingers,omitempty"`
	Person  bool           `json:"person,omitempty"` // the keys of a panel are a person's: iOS corrects them as in the hand
}

func (l *liveLine) encode() []byte {
	out, _ := json.Marshal(l)
	return append(out, '\n')
}

// onTouch takes one touch message and returns the line to send when the touch ends, nil otherwise.
func (t *touch) onTouch(raw []byte, s screen, now time.Time) *liveLine {
	var m touchMessage
	if json.Unmarshal(raw, &m) != nil || m.X == nil || m.Y == nil {
		return nil
	}
	x, y := s.point(*m.X, *m.Y)
	switch m.Type {
	case "begin":
		t.start, t.samples, t.active = now, []sample{{0, x, y}}, true
		return nil
	case "move":
		if !t.active {
			return nil
		}
		ms := float64(now.Sub(t.start).Milliseconds())
		last := t.samples[len(t.samples)-1]
		if ms > maxTouchMS || len(t.samples) >= maxSamples || ms-last.ms < minSampleMS {
			return nil
		}
		t.samples = append(t.samples, sample{ms, x, y})
		return nil
	case "end":
		if !t.active {
			return nil
		}
		t.active = false
		ms := min(float64(now.Sub(t.start).Milliseconds()), maxTouchMS)
		t.samples = append(t.samples, sample{max(ms, t.samples[len(t.samples)-1].ms), x, y})
		return gesture(t.samples)
	}
	return nil
}

// gesture is a whole touch as one line: a tap, with its hold, when it hardly moved and was held at most maxHoldMS;
// a touch with its samples otherwise.
func gesture(samples []sample) *liveLine {
	first, last := samples[0], samples[len(samples)-1]
	moved := 0.0
	for _, p := range samples {
		moved = max(moved, math.Hypot(p.x-first.x, p.y-first.y))
	}
	if moved < tapSlopPoints && last.ms <= maxHoldMS {
		x, y, hold := first.x, first.y, max(last.ms, minSampleMS)
		return &liveLine{Kind: "tap", X: &x, Y: &y, HoldMS: &hold}
	}
	finger := make([][3]float64, len(samples))
	for i, p := range samples {
		finger[i] = [3]float64{p.ms, round1(p.x), round1(p.y)}
	}
	return &liveLine{Kind: "touch", Fingers: [][][3]float64{finger}}
}

func round1(v float64) float64 { return math.Round(v*10) / 10 }

// keyMessage is T3 Code's 0x06 message: a HID keyboard usage going down or up.
type keyMessage struct {
	Type  string `json:"type"`
	Usage int    `json:"usage"`
}

// HID usages of the modifier keys.
const (
	usageCtrl, usageShift, usageAlt, usageCmd     = 224, 225, 226, 227
	usageRCtrl, usageRShift, usageRAlt, usageRCmd = 228, 229, 230, 231
)

// namedKeys are the keys that are sent as a key line: live's names for them (gesture.keyUsages).
var namedKeys = map[int]string{40: "return", 41: "escape", 42: "backspace", 43: "tab", 74: "home", 75: "pageup",
	76: "forwarddelete", 77: "end", 78: "pagedown", 79: "right", 80: "left", 81: "down", 82: "up"}

// keyboard turns key messages into type and key lines: characters collect into one type line, sent typePause after the
// last one, when maxTypeChars collect, or before any other key.
type keyboard struct {
	down    map[int]bool
	pending strings.Builder
}

// onKey returns the lines to send now. A character with ctrl, alt or cmd held is a chord key line (cmd+a).
func (k *keyboard) onKey(raw []byte) []*liveLine {
	var m keyMessage
	if json.Unmarshal(raw, &m) != nil || m.Usage <= 0 || m.Usage > 255 {
		return nil
	}
	if k.down == nil {
		k.down = map[int]bool{}
	}
	if m.Type == "up" {
		delete(k.down, m.Usage)
		return nil
	}
	if m.Type != "down" {
		return nil
	}
	if m.Usage >= usageCtrl && m.Usage <= usageRCmd {
		k.down[m.Usage] = true
		return nil
	}
	shift := k.down[usageShift] || k.down[usageRShift]
	chord := k.chord()
	if ch, ok := usageChar(m.Usage, shift); ok && chord == "" {
		k.pending.WriteRune(ch)
		if k.pending.Len() >= maxTypeChars {
			return k.flush()
		}
		return nil
	}
	name, ok := namedKeys[m.Usage]
	if !ok {
		ch, isChar := usageChar(m.Usage, false) // a character here has a chord held: onKey typed it above otherwise
		if !isChar || ch == ' ' {
			return k.flush()
		}
		name = string(ch)
	}
	return append(k.flush(), &liveLine{Kind: "key", Name: chord + name, Person: true})
}

// chord is the held ctrl, alt and cmd as a prefix of a key name ("cmd+"); empty when none is held.
func (k *keyboard) chord() string {
	var parts []string
	for _, m := range []struct {
		name string
		l, r int
	}{{"ctrl", usageCtrl, usageRCtrl}, {"alt", usageAlt, usageRAlt}, {"cmd", usageCmd, usageRCmd}} {
		if k.down[m.l] || k.down[m.r] {
			parts = append(parts, m.name)
		}
	}
	if len(parts) == 0 {
		return ""
	}
	return strings.Join(parts, "+") + "+"
}

// flush is the collected characters as one type line, if any.
func (k *keyboard) flush() []*liveLine {
	if k.pending.Len() == 0 {
		return nil
	}
	line := &liveLine{Kind: "type", Text: k.pending.String(), Person: true}
	k.pending.Reset()
	return []*liveLine{line}
}

// usageChar is the character a HID usage types on a US keyboard, with shift or not.
func usageChar(usage int, shift bool) (rune, bool) {
	switch {
	case usage >= 4 && usage <= 29:
		if shift {
			return rune('A' + usage - 4), true
		}
		return rune('a' + usage - 4), true
	case usage >= 30 && usage <= 39:
		plain, shifted := "1234567890", "!@#$%^&*()"
		if shift {
			return rune(shifted[usage-30]), true
		}
		return rune(plain[usage-30]), true
	case usage == 44:
		return ' ', true
	}
	plain, shifted := map[int]rune{45: '-', 46: '=', 47: '[', 48: ']', 49: '\\', 51: ';', 52: '\'', 53: '`', 54: ',', 55: '.', 56: '/'},
		map[int]rune{45: '_', 46: '+', 47: '{', 48: '}', 49: '|', 51: ':', 52: '"', 53: '~', 54: '<', 55: '>', 56: '?'}
	if shift {
		ch, ok := shifted[usage]
		return ch, ok
	}
	ch, ok := plain[usage]
	return ch, ok
}

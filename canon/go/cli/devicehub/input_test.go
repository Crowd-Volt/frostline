package devicehub

import (
	"encoding/json"
	"fmt"
	"math"
	"strings"
	"testing"
	"time"
)

func TestTouchFractionsBecomeInterfacePoints(t *testing.T) {
	portrait := screen{w: 400, h: 800, orientation: "portrait"}
	for _, c := range []struct {
		s            screen
		fx, fy       float64
		wantX, wantY float64
	}{
		{portrait, 0.5, 0.25, 200, 200},
		{portrait, -1, 2, 0, 800},
		{portrait, math.NaN(), 0.5, 0, 400},
		{screen{w: 400, h: 800, orientation: "landscape_left"}, 0.25, 0.5, 400, 100}, // y'=x·w: the frame stays portrait
		{screen{w: 400, h: 800, orientation: "landscape_right"}, 0.25, 0.5, 400, 300},
		{screen{w: 400, h: 800, orientation: "portrait_upside_down"}, 0.25, 0.5, 300, 400},
		{screen{w: 800, h: 400, orientation: "landscape_left"}, 0.25, 0.5, 200, 200}, // a wide frame is the interface
	} {
		x, y := c.s.point(c.fx, c.fy)
		if x != c.wantX || y != c.wantY {
			t.Errorf("%v (%v,%v) = (%v,%v), want (%v,%v)", c.s, c.fx, c.fy, x, y, c.wantX, c.wantY)
		}
	}
}

func touchBody(kind string, x, y float64) []byte {
	out, _ := json.Marshal(map[string]any{"type": kind, "x": x, "y": y})
	return out
}

func TestAShortStillTouchIsATapWithItsHold(t *testing.T) {
	s := screen{w: 400, h: 800, orientation: "portrait"}
	var tc touch
	at := time.Unix(100, 0)
	if tc.onTouch(touchBody("begin", 0.5, 0.5), s, at) != nil || tc.onTouch(touchBody("move", 0.505, 0.5), s, at.Add(40*time.Millisecond)) != nil {
		t.Fatal("a line before the end")
	}
	line := tc.onTouch(touchBody("end", 0.505, 0.5), s, at.Add(90*time.Millisecond))
	if line == nil || line.Kind != "tap" || *line.X != 200 || *line.Y != 400 || *line.HoldMS != 90 {
		t.Fatalf("line %s", line.encode())
	}
	quick := touch{}
	quick.onTouch(touchBody("begin", 0.1, 0.1), s, at)
	if line := mustLine(t, quick.onTouch(touchBody("end", 0.1, 0.1), s, at)); *line.HoldMS != minSampleMS {
		t.Fatalf("a zero hold: %v", *line.HoldMS)
	}
	long := touch{}
	long.onTouch(touchBody("begin", 0.1, 0.1), s, at)
	if line := mustLine(t, long.onTouch(touchBody("end", 0.1, 0.1), s, at.Add(12*time.Second))); line.Kind != "touch" {
		t.Fatalf("a hold past live's tap limit is %s", line.Kind)
	}
}

func TestAMovingTouchIsATouchThinnedToOneSamplePerFrame(t *testing.T) {
	s := screen{w: 400, h: 800, orientation: "portrait"}
	var tc touch
	at := time.Unix(100, 0)
	tc.onTouch(touchBody("begin", 0.5, 0.8), s, at)
	for i := 1; i <= 100; i++ { // every 4 ms: thinned to one in four
		tc.onTouch(touchBody("move", 0.5, 0.8-float64(i)*0.005), s, at.Add(time.Duration(i)*4*time.Millisecond))
	}
	line := mustLine(t, tc.onTouch(touchBody("end", 0.5, 0.3), s, at.Add(400*time.Millisecond)))
	if line.Kind != "touch" || len(line.Fingers) != 1 {
		t.Fatalf("line %s", line.encode())
	}
	finger := line.Fingers[0]
	if n := len(finger); n < 20 || n > 27 {
		t.Fatalf("%d samples", n)
	}
	for i := 1; i < len(finger)-1; i++ {
		if finger[i][0]-finger[i-1][0] < minSampleMS {
			t.Fatalf("samples %v and %v are closer than a frame", finger[i-1], finger[i])
		}
	}
	if first, last := finger[0], finger[len(finger)-1]; first != [3]float64{0, 200, 640} || last != [3]float64{400, 200, 240} {
		t.Fatalf("ends %v %v", first, last)
	}
}

func TestStrayTouchMessagesSendNothing(t *testing.T) {
	s := screen{w: 400, h: 800}
	var tc touch
	for _, body := range []string{`{"type":"end","x":0.5,"y":0.5}`, `{"type":"move","x":0.5,"y":0.5}`, `{"type":"begin"}`, `not json`,
		`{"type":"wiggle","x":0.5,"y":0.5}`} {
		if line := tc.onTouch([]byte(body), s, time.Now()); line != nil {
			t.Fatalf("%s sent %s", body, line.encode())
		}
	}
	tc.onTouch(touchBody("begin", 0.5, 0.5), s, time.Unix(1, 0))
	if line := mustLine(t, tc.onTouch(touchBody("end", 0.5, 0.5), s, time.Unix(30, 0))); line.Kind != "touch" ||
		line.Fingers[0][len(line.Fingers[0])-1][0] != maxTouchMS {
		t.Fatalf("a touch past live's limit: %s", line.encode())
	}
}

func keyBody(kind string, usage int) []byte {
	out, _ := json.Marshal(map[string]any{"type": kind, "usage": usage})
	return out
}

func press(k *keyboard, usages ...int) []*liveLine {
	var lines []*liveLine
	for _, u := range usages {
		lines = append(lines, k.onKey(keyBody("down", u))...)
		lines = append(lines, k.onKey(keyBody("up", u))...)
	}
	return lines
}

func TestKeysCollectIntoOneTypeLine(t *testing.T) {
	var k keyboard
	if lines := press(&k, 11, 12); len(lines) != 0 { // h i
		t.Fatalf("typed before a pause: %v", lines)
	}
	k.onKey(keyBody("down", usageShift))
	press(&k, 30, 4) // ! A
	k.onKey(keyBody("up", usageShift))
	press(&k, 44, 54, 56)  // space , /
	lines := press(&k, 40) // return flushes the text first
	if len(lines) != 2 || lines[0].Kind != "type" || lines[0].Text != "hi!A ,/" || lines[1].Kind != "key" || lines[1].Name != "return" {
		t.Fatalf("lines %+v", lines)
	}
	if lines := k.flush(); lines != nil {
		t.Fatalf("flushed twice: %+v", lines)
	}
}

func TestHeldModifiersMakeChordKeys(t *testing.T) {
	var k keyboard
	k.onKey(keyBody("down", usageCmd))
	lines := press(&k, 4) // cmd+a
	k.onKey(keyBody("down", usageRShift))
	lines = append(lines, press(&k, 80)...) // cmd+left with shift: shift is no chord part
	if len(lines) != 2 || lines[0].Name != "cmd+a" || lines[1].Name != "cmd+left" {
		t.Fatalf("lines %+v", lines)
	}
	k.onKey(keyBody("up", usageCmd))
	k.onKey(keyBody("up", usageRShift))
	k.onKey(keyBody("down", usageCtrl))
	k.onKey(keyBody("down", usageAlt))
	if lines := press(&k, 30); len(lines) != 1 || lines[0].Name != "ctrl+alt+1" {
		t.Fatalf("lines %+v", lines)
	}
	if lines := press(&k, 44); len(lines) != 0 { // live has no name for a chorded space
		t.Fatalf("ctrl+alt+space: %+v", lines)
	}
}

func TestTypeLinesStayWithinLivesLimit(t *testing.T) {
	var k keyboard
	var lines []*liveLine
	for range maxTypeChars + 5 {
		lines = append(lines, press(&k, 4)...)
	}
	lines = append(lines, k.flush()...)
	if len(lines) != 2 || len(lines[0].Text) != maxTypeChars || lines[1].Text != "aaaaa" {
		t.Fatalf("%d lines", len(lines))
	}
}

func TestEveryKeyOfAPanelIsAPersons(t *testing.T) {
	var k keyboard
	for _, l := range append(press(&k, 4), press(&k, 40)...) { // an a, then return
		if !strings.Contains(string(l.encode()), `"person":true`) {
			t.Errorf("%s", l.encode())
		}
	}
	if k.pending.Len() != 0 {
		t.Fatal("return did not send the text before it")
	}
}

func TestKeysTheHubCannotNameSendNothing(t *testing.T) {
	var k keyboard
	for _, body := range []string{`{"type":"down","usage":0}`, `{"type":"down","usage":999}`, `{"type":"down","usage":58}`,
		`{"type":"press","usage":4}`, `junk`} {
		if lines := k.onKey([]byte(body)); len(lines) != 0 {
			t.Fatalf("%s sent %+v", body, lines)
		}
	}
	if k.pending.Len() != 0 {
		t.Fatal("text collected from keys the hub cannot name")
	}
}

func TestTypedTextIsNeverInATraceLine(t *testing.T) {
	line := (&liveLine{Kind: "type", Text: "hunter2"}).encode()
	if !strings.Contains(string(line), "hunter2") {
		t.Fatal("the line lost its text")
	}
	h := &helper{server: &server{now: time.Now}, device: device{Name: "alpha"},
		session: &session{inputs: make(chan []byte), ended: make(chan struct{}), changed: make(chan struct{})}}
	var traced []string
	h.server.trace = func(format string, args ...any) { traced = append(traced, fmt.Sprintf(format, args...)) }
	h.send(&liveLine{Kind: "type", Text: "hunter2"}, false, time.Now()) // the queue takes nothing: dropped and traced
	if len(traced) != 1 || strings.Contains(strings.Join(traced, ""), "hunter2") {
		t.Fatalf("trace %v", traced)
	}
}

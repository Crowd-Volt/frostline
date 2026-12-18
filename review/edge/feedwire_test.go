package main

import (
	"fmt"
	"math/rand"
	"strings"
	"testing"
	"time"
)

// A device's scene, started: the feed has a stream to send.
func startedScene(t *testing.T, index uint8) (*device, *sceneSource) {
	t.Helper()
	rnd := rand.New(rand.NewSource(3))
	g := &grid{index: index}
	d := &device{name: "phone", grid: g, sources: []source{g}}
	s := &sceneSource{f: newSceneFeed(0), g: g}
	d.scene = s
	d.sources = append([]source{s}, d.sources...)
	s.put(sceneRec(map[string]any{"scene": 1, "w": 402, "h": 874}, nil))
	s.put(sceneRec(map[string]any{"fls1": 1, "tag": "hello"}, fls1Msg(0x10, 0, 30, rnd)))
	s.put(sceneRec(map[string]any{"fls1": 2, "tag": "snapshot", "seq": 1, "images": []string{}}, fls1Msg(0x11, 1, 5000, rnd)))
	if s.ended {
		t.Fatal("the feed refused a good record")
	}
	return d, s
}

func TestScenePartsSayTheirDeviceAndFitAPacket(t *testing.T) {
	_, s := startedScene(t, 7)
	now := time.Now()
	parts := 0
	for u, in := s.due(now); in == 0 && parts < 100; u, in = s.due(now) {
		p := s.take(room{now: now, limit: packetLimit, budget: 1e6, free: 8})
		if p == nil {
			break
		}
		if p.kind != kindScene || p.body[0] != 7 || p.from != s {
			t.Fatalf("a part of kind %d for device %d from %v", p.kind, p.body[0], p.from)
		}
		if len(p.body)+packetHead > packetLimit {
			t.Fatalf("a part of %d bytes in a packet of %d", len(p.body), packetLimit)
		}
		if u != ahead && p.body[1] != partImage {
			t.Fatalf("part %d is %v, not ahead of the pictures", p.body[1], u)
		}
		s.read(p) // the page has it: the feed sees its own parcel, the index gone
		parts++
	}
	if parts < 2 {
		t.Fatalf("%d parts for a snapshot of 5 KB", parts)
	}
}

func TestADeviceWithoutAnIndexSendsNoScene(t *testing.T) {
	_, s := startedScene(t, 0)
	if _, in := s.due(time.Now()); in != never {
		t.Fatal("a scene went before the page could know its device")
	}
}

func TestACoveredScreenRestsItsPictures(t *testing.T) {
	d, s := startedScene(t, 3)
	d.grid.seq, d.grid.sent = 2, 1 // a frame waits
	now := time.Now()
	for range 20 { // the stream goes
		if p := s.take(room{now: now, limit: packetLimit, budget: 1e6, free: 8}); p == nil {
			break
		}
	}
	if from, _, in := d.due(now); from != source(d.grid) || in != 0 {
		t.Fatalf("with the scene sent, the next is %T in %v, not the frame", from, in)
	}
	s.f.hear([]byte(`{"covers":true,"stream":1}`))
	if from, _, in := d.due(now); from == source(d.grid) && in != never {
		t.Fatal("the page draws all of the screen, and its pictures still go")
	}
	s.f.hear([]byte(`{"covers":false,"stream":1}`))
	if from, _, _ := d.due(now); from != source(d.grid) {
		t.Fatal("the page cuts again, and gets no pictures")
	}
}

func TestSceneRecordsAreNeverTalk(t *testing.T) {
	v := &viewer{wake: make(chan struct{}, 1), devices: map[string]*screen{}, sessions: map[string]string{}}
	big := make([]byte, 8<<20)
	for range 7 {
		v.put(&record{Device: "phone", Source: "scene", line: []byte("{}\n"), body: big})
	}
	v.put(&record{Device: "other", Source: "scene", line: []byte("{}\n")})
	if v.talking != 0 || len(v.talk) != 0 {
		t.Fatalf("%d bytes of scene stand in the talk queue: they would hold up every device's pictures", v.talking)
	}
	v.put(&record{Device: "phone", Source: "scene", line: []byte("{}\n"), body: big}) // past sceneQueued
	if !v.sceneBroken["phone"] || len(v.scenes["phone"]) != 0 || v.sceneBytes != 3 {
		t.Fatalf("too much scene: broken %v, %d records and %d bytes kept", v.sceneBroken["phone"], len(v.scenes["phone"]), v.sceneBytes)
	}
	if len(v.scenes["other"]) != 1 {
		t.Fatal("one device's scene ended another's")
	}
	one := 1
	v.put(&record{Device: "other", Source: "status", Live: &one, Session: "s2", line: []byte("{}\n")})
	if len(v.scenes["other"]) != 1 {
		t.Fatal("a status that comes after a scene's first records dropped them: the feed never starts")
	}
	v.put(&record{Device: "phone", Source: "status", Live: &one, Session: "s2", line: []byte("{}\n")})
	if v.sceneBroken["phone"] {
		t.Fatal("a new session of the device starts without a scene")
	}
}

func TestThePageSaysLittleToAFeed(t *testing.T) {
	l := &tileLink{sceneHeard: make(chan []byte, 64), heard: make(chan []byte, 1), wake: make(chan struct{}, 1)}
	l.hear(append([]byte{kindScene, 4}, strings.Repeat("x", hearMost+1)...))
	l.hear([]byte{kindScene, 4})
	if len(l.sceneHeard) != 0 {
		t.Fatal("a feed heard more than it may, or nothing at all")
	}
	l.hear(append([]byte{kindScene, 4}, `{"covers":true}`...))
	if got := <-l.sceneHeard; got[0] != 4 || string(got[1:]) != `{"covers":true}` {
		t.Fatalf("the feed heard %q", got)
	}
}

// SEC-3337 M2: a device whose session ends and comes back under its name goes on with the stream numbers it had, so the
// page's newest stream is never older than one the feed sends again.
func TestStreamsCountOnAcrossSessions(t *testing.T) {
	w := &sender{seen: newReceipts(time.Now())}
	old := &device{name: "dev", grid: &grid{index: 1}}
	w.devices = []*device{old}
	w.sceneOf(old).f.stream = 5
	w.forget("dev")
	d := &device{name: "dev", grid: &grid{index: 2}}
	w.devices = []*device{d}
	if got := w.sceneOf(d).f.stream; got != 5 {
		t.Fatalf("the new session's feed starts at stream %d, not past 5", got)
	}
	o := &device{name: "other", grid: &grid{index: 3}}
	w.devices = append(w.devices, o)
	if got := w.sceneOf(o).f.stream; got != 0 {
		t.Fatalf("another name starts after stream %d", got)
	}
}

// #3383: a tile made anew on a page (the grid's tile gave way to the focused one) has no stream of a scene that already
// streams. What it says gets the device's pictures going at once, though the tile before it covered the screen, and its ask
// for the stream it knows of gets it a stream of its own, from the base, within againFloor.
func TestATileMadeAnewGetsPicturesAtOnceAndItsSceneWithinAFloor(t *testing.T) {
	d, s := startedScene(t, 3)
	now := time.Unix(1000, 0)
	send := func(p *pagePlayer) {
		for range 200 {
			if _, in := s.due(now); in != 0 {
				return
			}
			pc := s.take(room{now: now, limit: packetLimit, budget: 1e6, free: 8})
			if pc == nil {
				return
			}
			p.part(pc.body[1:])
			s.read(pc)
		}
	}
	first := newPage(t)
	send(first)
	if first.starts != 1 || first.snaps != 1 {
		t.Fatalf("the first tile opened %d streams and %d snapshots", first.starts, first.snaps)
	}
	shown := s.f.stream
	s.f.hear(first.says())
	s.f.hear(fmt.Appendf(nil, `{"covers":true,"drawn":1,"stream":%d}`, shown))
	d.grid.seq, d.grid.sent = 2, 1 // the device moved: a frame waits
	if from, _, in := d.due(now); from == source(d.grid) && in != never {
		t.Fatal("the first tile covers the screen, and its pictures still go")
	}
	// the first tile is gone; the new one says it has no stream, and asks for the one the page last opened
	s.f.hear([]byte(`{"covers":false,"drawn":0,"stream":-1}`))
	if from, _, _ := d.due(now); from != source(d.grid) {
		t.Fatal("a tile with no stream gets no pictures")
	}
	asked := now
	s.f.hear(fmt.Appendf(nil, `{"again":%d}`, shown))
	again := newPage(t)
	for again.starts == 0 && now.Sub(asked) <= againFloor {
		send(again)
		now = now.Add(50 * time.Millisecond)
	}
	if again.starts != 1 || again.stream != shown+1 || again.snaps != 1 {
		t.Fatalf("%v after its ask the new tile has %d streams (stream %d, %d snapshots), not stream %d from the base",
			now.Sub(asked), again.starts, again.stream, again.snaps, shown+1)
	}
	if s.f.covers() {
		t.Fatal("a new stream is covered before its page said it draws it")
	}
}

// #3383: a stream that starts again starts uncovered: the page covers nothing of it until it says so for that stream.
func TestARestartedStreamIsNotCoveredUntilThePageSaysSo(t *testing.T) {
	f := newSceneFeed(0)
	secStart(t, f)
	f.hear(fmt.Appendf(nil, `{"covers":true,"drawn":1,"stream":%d}`, f.stream))
	if !f.covers() {
		t.Fatal("the page's covers was not heard")
	}
	f.restart()
	f.due(time.Unix(1000, 0))
	if p := f.take(room{limit: 1200}); p == nil || f.z == nil {
		t.Fatal("the stream did not start again")
	}
	if f.covers() {
		t.Fatalf("stream %d is covered by what the page said of the stream before it", f.stream)
	}
}

// #3383: what a page's asks restart is capped for its whole link, not only for each feed: a page that asks for every one of its
// devices' streams again and again, as tiles made anew in a loop would, restarts at most againBurst at once and one each
// againEvery after. An ask after a quiet while is answered at once.
func TestAPagesAsksRestartFewStreamsAcrossItsLink(t *testing.T) {
	w := &sender{seen: newReceipts(time.Now())}
	feeds := make([]*sceneFeed, 0, 4)
	for i := range 4 {
		d := &device{name: fmt.Sprintf("dev%d", i), grid: &grid{index: uint8(i + 1)}} //nolint:gosec // four
		w.devices = append(w.devices, d)
		f := w.sceneOf(d).f
		secStart(t, f)
		feeds = append(feeds, f)
	}
	now := time.Unix(1000, 0)
	starts := func() (n int) {
		for _, f := range feeds {
			n += int(f.stream)
		}
		return n
	}
	before := starts()
	const span = 60 * time.Second
	for end := now.Add(span); now.Before(end); now = now.Add(10 * time.Millisecond) {
		for _, f := range feeds {
			f.hear(fmt.Appendf(nil, `{"again":%d}`, f.stream))
			f.due(now)
			if f.ready() {
				f.take(room{now: now, limit: 1200})
			}
		}
	}
	most := againBurst + int(span/againEvery) + 1
	got := starts() - before
	if got > most || got < most-2 {
		t.Fatalf("asks every 10 ms on %d feeds for %v restarted %d streams, not about %d", len(feeds), span, got, most)
	}
	if got > 21 { // the numbers themselves: 10 at once, then one each 6 s; loosening them shows here
		t.Fatalf("%d restarts in a minute of asks; at most 21", got)
	}
	// the budget does not grow past againBurst while the page is quiet
	now, before = now.Add(time.Hour), starts()
	for end := now.Add(30 * time.Second); now.Before(end); now = now.Add(10 * time.Millisecond) {
		for _, f := range feeds {
			f.hear(fmt.Appendf(nil, `{"again":%d}`, f.stream))
			f.due(now)
			if f.ready() {
				f.take(room{now: now, limit: 1200})
			}
		}
	}
	if got := starts() - before; got > againBurst+int(30*time.Second/againEvery)+1 {
		t.Fatalf("after an hour's quiet, 30 s of asks restarted %d streams: the budget grew past %d", got, againBurst)
	}
	// an ask past the budget waits for it, and is not dropped: every tile of a page that remounts many gets its stream
	asked := make([]uint16, len(feeds))
	for i, f := range feeds {
		asked[i] = f.stream
		f.hear(fmt.Appendf(nil, `{"again":%d}`, f.stream))
	}
	for end := now.Add(time.Duration(len(feeds)+1) * againEvery); now.Before(end); now = now.Add(10 * time.Millisecond) {
		for _, f := range feeds {
			f.due(now)
			if f.ready() {
				f.take(room{now: now, limit: 1200})
			}
		}
	}
	for i, f := range feeds {
		if f.stream == asked[i] {
			t.Fatalf("feed %d asked once past the budget and never restarted (stream %d)", i, f.stream)
		}
	}
	now = now.Add(againBurst * againEvery) // quiet: the budget is whole again
	f := feeds[0]
	at := f.stream
	f.hear(fmt.Appendf(nil, `{"again":%d}`, f.stream))
	if f.due(now); !f.ready() || f.stream != at {
		t.Fatal("an ask after a quiet while waits")
	}
}

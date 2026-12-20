package main

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"log"
	"slices"
	"time"
)

const (
	quick  = 3 * time.Millisecond
	actFor = 400 * time.Millisecond // an input changes the screen within this: what makes a picture sharper waits for that
)

// sender is one page's loop: it alone touches the grids and the receipts.
type sender struct {
	t       *tileLink
	v       *viewer
	l       *link
	out     *chunks
	seen    *receipts
	said    time.Time // when the page was last told how old its pictures are
	logged  time.Time
	tried   time.Time // when tiles last went out
	pinged  time.Time
	devices []*device
	streams map[string]uint16 // the last scene stream of each name the page was sent: a new session's feed counts on from it
	asks    againBudget       // the restarts the page's asks may make, across its scene feeds (scene.go)
	floor   int               // where the device served last stood before that
	bytes   int
	again   int // bytes of packets sent twice
	index   uint8
}

// source is something of one device that the page is sent. The sender alone calls it, and decides when it goes.
type source interface {
	// due says how urgent what it has is, and how long until it may go: 0 now, never when there is nothing.
	due(now time.Time) (urgency, time.Duration)
	// take gives the next parcel, which goes at once; nil: there is none after all.
	take(r room) *parcel
	// lost says the page did not name the parcel in time. What goes instead is the source's to decide.
	lost(p *parcel)
}

// urgency orders what one device has to send. Between devices it counts for nothing: there the fewest bytes go first.
type urgency int

const (
	ahead  urgency = iota // before the device's frames: a scene's changes, small
	beside                // the device's frames
	spare                 // only with room left over: what makes a picture sharper
)

const never = time.Duration(-1)

// room is what one packet may hold, and what the link carries for this device in the time a frame takes.
type room struct {
	now    time.Time
	limit  int
	budget float64
	free   int // packets the connections take now
}

type parcel struct {
	kind  byte // kindTiles, unless a scene's
	from  source
	of    any // the source's own
	body  []byte
	twice bool // worth a second connection when nothing newer waits
	both  bool // worth two connections at once
}

// device is one device on the page.
type device struct {
	name    string
	sources []source
	grid    *grid
	scene   *sceneSource // its scene, once the server sent one
	spent   int          // bytes of it that went
	waiting bool         // it had something to send when last asked
}

// due is the most urgent of its sources that may send now, or else the one that may soonest.
func (d *device) due(now time.Time) (first source, how urgency, in time.Duration) {
	in = never
	for _, s := range d.sources {
		if s == source(d.grid) && d.scene != nil && d.scene.f.covers() {
			continue // the page draws all of this screen itself
		}
		u, wait := s.due(now)
		if wait != never && (in == never || wait < in || wait == in && u < how) {
			first, how, in = s, u, wait
		}
	}
	return first, how, in
}

func (w *sender) shows(index uint8, seq uint32) {
	for _, d := range w.devices {
		if d.grid.index == index {
			d.grid.shows(seq)
		}
	}
}

// absorb takes the pictures that came, the newest of each device only.
func (w *sender) absorb() error {
	w.v.mu.Lock()
	var pictures []*record
	for _, name := range w.v.order {
		s := w.v.devices[name]
		if s == nil {
			continue
		}
		if s.ended { // its pictures end with it, the ones on their way too
			s.ended = false
			w.forget(name)
		}
		if s.next != nil {
			s.next.Session = w.v.sessions[name]
			pictures = append(pictures, s.next)
			s.next = nil
		}
	}
	w.v.mu.Unlock()
	for _, p := range pictures {
		d := w.device(p.Device)
		if d == nil {
			g := &grid{}
			d = &device{name: p.Device, grid: g, sources: []source{g}, spent: w.floor}
			w.devices = append(w.devices, d)
		}
		g := d.grid
		was := g.seq
		fresh, err := g.show(p.body, p.at)
		if err == nil && g.seq != was { // a picture that looks as the last one keeps that one's time
			g.media = frameMedia(p.Media)
		}
		if err != nil || !fresh {
			continue
		}
		for taken := true; taken; { // not one that a device on the page has
			w.index++
			taken = slices.ContainsFunc(w.devices, func(o *device) bool { return o != d && o.grid.index == w.index })
		}
		g.index = w.index
		line, err := json.Marshal(map[string]any{"source": "grid", "device": p.Device, "session": p.Session, "index": g.index, "w": g.size.X, "h": g.size.Y})
		if err != nil {
			return err
		}
		if err := w.out.write(append(line, '\n'), nil); err != nil {
			return err
		}
	}
	w.scenes()
	return nil
}

func (w *sender) device(name string) *device {
	for _, d := range w.devices {
		if d.name == name {
			return d
		}
	}
	return nil
}

// forget drops what is kept of a device: its next picture starts a new screen, and what is on its way is not sent again.
func (w *sender) forget(name string) {
	d := w.device(name)
	if d == nil {
		return
	}
	if d.scene != nil {
		if w.streams == nil {
			w.streams = map[string]uint16{}
		}
		w.streams[name] = d.scene.f.stream
	}
	w.devices = slices.DeleteFunc(w.devices, func(o *device) bool { return o == d })
	for n, p := range w.seen.out {
		if slices.Contains(d.sources, p.from) {
			delete(w.seen.out, n)
		}
	}
}

// speak sends the records that go over the stream, when nothing waits in front of them.
func (w *sender) speak(unsent int) (left bool, err error) {
	if unsent > talkRoom {
		return true, nil
	}
	w.v.mu.Lock()
	talk, left := w.v.said(4 * talkRoom)
	w.v.mu.Unlock()
	for _, t := range talk {
		if err := w.out.write(t.line, t.body); err != nil {
			return false, err
		}
	}
	return left, nil
}

// turn does what is due now and says how long nothing will be.
func (w *sender) turn(now time.Time) (time.Duration, error) {
	for more := true; more; {
		select {
		case raw := <-w.t.heard:
			_ = w.seen.take(raw, now, w.shows)
		default:
			more = false
		}
	}
	w.heardScene()
	w.seen.overdue(now, func(p *sentPacket) { p.from.lost(p.parcel) })
	unsent := w.l.unsent()
	left, err := w.speak(unsent)
	if err != nil {
		return 0, err
	}
	w.t.mu.Lock()
	talk, sockets, acted := w.t.talk, w.t.sockets, w.t.acted
	w.t.mu.Unlock()
	lanes := make([]*socket, 0, len(sockets))
	for _, k := range sockets {
		if k != talk {
			lanes = append(lanes, k)
		}
	}
	if now.Sub(w.pinged) > w.t.server.pings() {
		w.pinged = now
		for _, k := range sockets {
			if k.write(opPing, nil) != nil {
				_ = k.conn.Close()
			}
		}
	}
	wait := 250 * time.Millisecond
	if left {
		wait = quick
	}
	switch {
	case len(lanes) > 0 && talk != nil:
		wait = min(wait, w.spread(now, lanes, now.Sub(acted) < actFor))
	default: // no connection beside the stream (yet, or the browser's network allows none): the tiles go over the stream
		var busy bool
		if busy, err = w.overStream(now, unsent); err != nil {
			return 0, err
		}
		if busy {
			wait = quick
		}
	}
	if w.t.server.verbose && now.Sub(w.logged) > 5*time.Second {
		w.logged = now
		log.Printf("edge: %d connections, drawn after %v (%v), late %d of %d packets, %d KB and %d KB twice; window %d KB/s%s", len(sockets),
			w.seen.srtt.Round(time.Millisecond), w.seen.jitter.Round(time.Millisecond), w.seen.late, w.seen.total, w.bytes>>10, w.again>>10, int(carry(lanes))>>10, w.state(now))
	}
	return wait, w.words(now, talk, unsent)
}

func (w *sender) state(now time.Time) (out string) {
	for _, d := range w.devices {
		g := d.grid
		out += fmt.Sprintf("; %s picture %d sent %d shown %d (%v behind) %d strips wait", d.name, g.seq, g.sent, g.shown, g.behind(now).Round(time.Millisecond), len(g.queue))
	}
	return out + fmt.Sprintf("; number %d read %d quiet %v", w.seen.number, w.seen.newest, w.seen.quiet(now))
}

// room is how many packets a connection takes now without one of them standing in its queue.
func (s *socket) room() int {
	if s.link.unsent() > 0 {
		return 0
	}
	return int(s.link.last.window) - int(s.link.last.unacked)
}

func carry(lanes []*socket) (rate float64) {
	for _, k := range lanes {
		rate += k.link.carries()
	}
	return rate
}

// spread sends what is due over the connections that take it now.
func (w *sender) spread(now time.Time, lanes []*socket, acted bool) time.Duration {
	type lane struct {
		k    *socket
		room int
	}
	w.seen.allow(carry(lanes))
	open, free, all := make([]lane, 0, len(lanes)), 0, 0
	for _, k := range lanes {
		if r := k.room(); r > 0 {
			open = append(open, lane{k, r})
			free += r
		}
		all += int(k.link.last.window)
	}
	keepFree := max(3, all*2/5) // what sharpens a screen leaves this much for the next frame: it would stand behind it
	if len(open) == 0 {
		return quick
	}
	if (w.seen.full() || w.seen.quiet(now)) && now.Sub(w.tried) < 150*time.Millisecond { // the page draws nothing: it, or every connection, is behind
		return quick
	}
	w.tried = now
	if w.absorb() != nil {
		return quick
	}
	budget := carry(lanes) * passTime.Seconds()
	stuck := func(k *socket) bool { // its last packets did not come through in time: behind a loss, what it carries waits
		for _, p := range w.seen.out {
			if p.by == k && now.Sub(p.at) > w.seen.srtt+w.seen.jitter+20*time.Millisecond && w.seen.srtt > 0 {
				return true
			}
		}
		return false
	}
	slices.SortStableFunc(open, func(a, b lane) int { return b.room - a.room })
	if moving := slices.DeleteFunc(slices.Clone(open), func(l lane) bool { return stuck(l.k) }); len(moving) > 0 {
		open = moving
	}
	if w.seen.full() || w.seen.quiet(now) {
		open = []lane{{open[0].k, 1}}
	}
	limit := packetLimit
	if w.seen.srtt < 60*time.Millisecond { // a near page loses little, and a large strip costs it no more to draw than a small one
		limit = min(max(limit, int(budget/12)), 32<<10)
	}
	// one connection after the other, the one with the most room first: a frame on few of them waits for few when one is stopped
	// by a loss, and the next frame goes on others
	for i := 0; i < len(open); {
		l := &open[i]
		next := w.gather(room{now, limit, budget, free}, !acted && free > keepFree && w.seen.waiting() < w.seen.most/2)
		if next == nil {
			wait, more := w.rests(now)
			for _, o := range open[i:] {
				w.twice(now, o.k, more)
			}
			return wait
		}
		w.tellMedia(mediaLine(next))
		packet := w.packet(next, now)
		w.seen.sent(&sentPacket{parcel: next, number: w.seen.number, at: now, by: l.k, raw: packet})
		took := 1 + len(packet)/(packetLimit+1)
		free -= took
		if l.room -= took; w.seen.full() {
			open = open[:i+1]
			l.room = 0
		}
		if l.k.write(opBinary, packet) != nil {
			_ = l.k.conn.Close()
			l.room = 0
		}
		if next.both {
			o := &open[len(open)-1] // the one with the least to do
			for j := i + 1; j < len(open); j++ {
				if open[j].room > o.room {
					o = &open[j]
				}
			}
			if o.k != l.k && o.room > 0 {
				if sent := w.seen.out[w.seen.number]; sent != nil {
					sent.raw = nil
				}
				w.again += len(packet)
				free -= took
				if o.room -= took; o.k.write(opBinary, packet) != nil {
					_ = o.k.conn.Close()
				}
			}
		}
		for i < len(open) && open[i].room <= 0 {
			i++
		}
	}
	return quick
}

func (w *sender) packet(p *parcel, now time.Time) []byte {
	w.seen.number++
	packet := make([]byte, packetHead, packetHead+len(p.body))
	packet[0] = kindTiles
	if p.kind != 0 {
		packet[0] = p.kind
	}
	binary.BigEndian.PutUint32(packet[1:], w.seen.number)
	binary.BigEndian.PutUint32(packet[5:], w.seen.clock(now))
	packet = append(packet, p.body...)
	w.bytes += len(packet)
	return packet
}

// twice sends the packets still on their way once more on another connection, while there is nothing newer to send: that a
// packet was lost is known a round trip later, and this one is there by then. While more waits for room, only the
// parcels that ask for it: more of a picture is worth more than the same once more.
func (w *sender) twice(now time.Time, k *socket, more bool) {
	left := 6
	for _, p := range w.seen.out {
		if left == 0 || k.room() <= 2 {
			return
		}
		if p.raw == nil || p.by == k || more && !p.twice || now.Sub(p.at) < 15*time.Millisecond {
			continue
		}
		left--
		w.again += len(p.raw)
		raw := p.raw
		if p.raw = nil; k.write(opBinary, raw) != nil {
			return
		}
	}
}

// gather names the next parcel: of the devices with something to send, the one that was sent the fewest bytes gives it. So one
// whose screen never rests leaves the others their share. What can wait goes when no device has anything else and there is room to
// spare. nil: there is nothing to send now.
func (w *sender) gather(r room, idle bool) *parcel {
	moving := 0
	var first *device
	for _, d := range w.devices {
		_, how, in := d.due(r.now)
		due := in == 0 && how < spare
		if due && !d.waiting { // quiet time saved it nothing up
			d.spent = max(d.spent, w.floor)
		}
		if d.waiting = due; due && (first == nil || d.spent < first.spent) {
			first = d
		}
		if due || r.now.Sub(d.grid.still) < 2*restAfter {
			moving++
		}
	}
	r.budget /= float64(max(1, moving))
	if first != nil {
		return w.take(first, r)
	}
	if !idle {
		return nil
	}
	for _, d := range slices.SortedStableFunc(slices.Values(w.devices), func(a, b *device) int { return a.spent - b.spent }) {
		if _, _, in := d.due(r.now); in == 0 {
			if p := w.take(d, r); p != nil {
				return p
			}
		}
	}
	return nil
}

func (w *sender) take(d *device, r room) *parcel {
	from, _, _ := d.due(r.now)
	p := from.take(r)
	if p != nil {
		p.from = from
		w.floor = d.spent
		d.spent += len(p.body)
	}
	return p
}

// rests is how long until some device has something to send, and whether any will without a new picture.
func (w *sender) rests(now time.Time) (wait time.Duration, more bool) {
	wait = 250 * time.Millisecond
	if len(w.seen.out) > 0 {
		wait = 15 * time.Millisecond
	}
	for _, d := range w.devices {
		if _, _, in := d.due(now); in != never {
			wait, more = min(wait, max(quick, in)), true
		}
	}
	return wait, more
}

// overStream sends tiles over the stream: a little at a time, and only when nothing waits in front of it. It has no receipts.
func (w *sender) overStream(now time.Time, unsent int) (busy bool, err error) {
	if unsent > 0 {
		return true, nil
	}
	if err := w.absorb(); err != nil {
		return false, err
	}
	budget := w.l.carries() * passTime.Seconds()
	next := w.gather(room{now, min(max(int(budget/2), packetLimit), 32<<10), budget, 1 << 10}, true)
	if next == nil {
		return false, nil
	}
	if line := mediaLine(next); line != nil {
		if err := w.out.write(line, nil); err != nil {
			return false, err
		}
	}
	packet := w.packet(next, now)
	if err := w.out.write(fmt.Appendf(nil, "{\"source\":\"tiles\",\"bytes\":%d}\n", len(packet)), packet); err != nil {
		return false, err
	}
	switch s := next.of.(type) { // the stream loses nothing and keeps the order
	case *strip:
		s.read()
	default:
		if rd, ok := next.from.(interface{ read(p *parcel) }); ok { // a scene's part: its feed hears it came
			rd.read(next)
		}
	}
	return true, nil
}

// words tells the page how old its pictures are and what became of its inputs.
func (w *sender) words(now time.Time, talk *socket, unsent int) error {
	w.t.mu.Lock()
	answers := make([]answer, 0, len(w.t.answers))
	for _, a := range w.t.answers {
		answers = append(answers, a)
	}
	w.t.mu.Unlock()
	every := 400 * time.Millisecond
	if len(answers) > 0 {
		every = 50 * time.Millisecond
	}
	if now.Sub(w.said) < every {
		return nil
	}
	w.said = now
	ages := map[string]int64{}
	for _, d := range w.devices {
		ages[d.name] = max(0, d.grid.behind(now)-w.seen.srtt/2).Milliseconds()
	}
	line, err := json.Marshal(map[string]any{"source": "link", "behind": ages, "answers": answers})
	if err != nil {
		return err
	}
	line = append(line, '\n')
	if talk != nil {
		if talk.link.unsent() > talkRoom {
			return nil // the page hears nothing, which says as much
		}
		if talk.write(opBinary, []byte{kindWords}, line) != nil {
			_ = talk.conn.Close()
		}
		return nil
	}
	if unsent > talkRoom {
		return nil
	}
	return w.out.write(line, nil)
}
